import copy
import logging
import threading
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from pymongo import MongoClient, ASCENDING
from pymongo.errors import PyMongoError

logger = logging.getLogger(__name__)


class _InMemoryCollection:
    """Thread-safe minimal PyMongo collection emulator for offline/testing environments."""

    def __init__(self) -> None:
        self._docs: List[Dict[str, Any]] = []
        self._lock = threading.Lock()

    def create_index(self, *args, **kwargs) -> None:
        return None

    @staticmethod
    def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
        for k, v in query.items():
            doc_val = doc.get(k)
            if isinstance(v, dict) and '$in' in v:
                if doc_val not in v['$in']:
                    return False
            elif doc_val != v:
                return False
        return True

    @staticmethod
    def _project(doc: Dict[str, Any], projection: Optional[Dict[str, int]]) -> Dict[str, Any]:
        result = copy.deepcopy(doc)
        if not projection:
            return result
        include_keys = [k for k, v in projection.items() if v and k != '_id']
        if include_keys:
            filtered = {k: result[k] for k in include_keys if k in result}
            if projection.get('_id', 1) and '_id' in result:
                filtered['_id'] = result['_id']
            return filtered
        if projection.get('_id') == 0:
            result.pop('_id', None)
        return result

    def update_one(self, query: Dict[str, Any], update: Dict[str, Any], upsert: bool = False) -> None:
        with self._lock:
            set_fields = copy.deepcopy(update.get('$set', {}))
            for doc in self._docs:
                if self._matches(doc, query):
                    doc.update(set_fields)
                    return
            if upsert:
                new_doc = copy.deepcopy(query)
                new_doc.update(set_fields)
                self._docs.append(new_doc)

    def find_one(self, query: Dict[str, Any], projection: Optional[Dict[str, int]] = None, sort=None) -> Optional[Dict[str, Any]]:
        with self._lock:
            matched = [d for d in self._docs if self._matches(d, query)]
            if not matched:
                return None
            if sort:
                key, direction = sort[0]
                matched.sort(key=lambda d: d.get(key) or 0, reverse=(direction < 0))
            return self._project(matched[0], projection)

    def find(self, query: Dict[str, Any], projection: Optional[Dict[str, int]] = None):
        with self._lock:
            matched = [self._project(d, projection) for d in self._docs if self._matches(d, query)]
        return _InMemoryCursor(matched)

    def insert_many(self, docs: List[Dict[str, Any]], ordered: bool = False) -> None:
        with self._lock:
            for d in docs:
                self._docs.append(copy.deepcopy(d))

    def delete_one(self, query: Dict[str, Any]) -> None:
        with self._lock:
            for idx, doc in enumerate(self._docs):
                if self._matches(doc, query):
                    self._docs.pop(idx)
                    return

    def delete_many(self, query: Dict[str, Any]) -> None:
        with self._lock:
            self._docs = [d for d in self._docs if not self._matches(d, query)]

    def bulk_write(self, ops: list, ordered: bool = False) -> None:
        for op in ops:
            # PyMongo UpdateOne stores filter in _filter and doc in _doc
            flt = getattr(op, '_filter', None) or {}
            doc = getattr(op, '_doc', None) or {}
            upsert = bool(getattr(op, '_upsert', False))
            self.update_one(flt, doc, upsert=upsert)

    def count_documents(self, query: Dict[str, Any]) -> int:
        with self._lock:
            return sum(1 for d in self._docs if self._matches(d, query))


class _InMemoryCursor:
    def __init__(self, items: List[Dict[str, Any]]) -> None:
        self._items = items

    def sort(self, key: str, direction: int = 1):
        self._items.sort(key=lambda d: d.get(key) or 0, reverse=(direction < 0))
        return self

    def __iter__(self):
        return iter(self._items)


class _InMemoryDatabase:
    """In-memory database mirroring MongoDB collections for isolated unit testing."""

    def __init__(self) -> None:
        self.form_schemas = _InMemoryCollection()
        self.submission_responses = _InMemoryCollection()
        self.platform_profile_payloads = _InMemoryCollection()
        self.score_breakdowns = _InMemoryCollection()


class MongoConnectionManager:
    """
    Manages the MongoDB Atlas connection pool and database handle for variable-schema
    document storage (form schemas, dynamic submission responses, raw coding platform
    payloads, and dynamic score breakdowns).
    """

    def __init__(self) -> None:
        self._client: Optional[MongoClient] = None
        self._db: Any = None
        self._db_name: str = 'ssvs_dynamic'
        self._uri: str = ''
        self._is_memory: bool = False
        self._indexes_initialized: bool = False

    def init_app(self, app) -> None:
        """Initialize MongoDB connection settings from Flask application config."""
        uri = (app.config.get('MONGO_DATABASE_URL') or '').strip()
        configured_db_name = (app.config.get('MONGO_DB_NAME') or 'ssvs_dynamic').strip()

        if app.config.get('TESTING') or not uri:
            self._reset()
            self._db = _InMemoryDatabase()
            self._is_memory = True
            if not app.config.get('TESTING') and not uri:
                logger.info("MONGO_DATABASE_URL not set; using in-memory dynamic document store.")
            return

        parsed = urlparse(uri)
        path_db = parsed.path.lstrip('/').split('/')[0] if parsed.path else ''
        db_name = path_db or configured_db_name or 'ssvs_dynamic'

        if self._client is not None and self._uri == uri and self._db_name == db_name:
            return

        self._reset()
        self._uri = uri
        self._db_name = db_name
        self._is_memory = False

        try:
            self._client = MongoClient(
                uri,
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                socketTimeoutMS=10000,
                maxPoolSize=20,
                minPoolSize=1,
                retryWrites=True,
                appname='SSVS-Portal',
            )
            self._db = self._client[self._db_name]
            self.ensure_indexes()
            logger.info("MongoDB connection initialized for database '%s'.", self._db_name)
        except Exception as exc:
            logger.warning("MongoDB initialization notice: %s", exc)
            self._reset()
            self._db = _InMemoryDatabase()
            self._is_memory = True

    def _reset(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
        self._client = None
        self._db = None
        self._uri = ''
        self._is_memory = False
        self._indexes_initialized = False

    def get_database(self) -> Any:
        """Return active PyMongo Database instance (or in-memory test database)."""
        return self._db

    def is_configured(self) -> bool:
        return self._db is not None

    def ensure_indexes(self) -> None:
        """Create indexes idempotently across dynamic collections."""
        if self._db is None or self._is_memory or self._indexes_initialized:
            return
        try:
            self._db.form_schemas.create_index([('form_id', ASCENDING)], unique=True, background=True)
            self._db.form_schemas.create_index([('form_uuid', ASCENDING)], background=True)

            self._db.submission_responses.create_index([('submission_id', ASCENDING)], unique=True, background=True)
            self._db.submission_responses.create_index([('submission_uuid', ASCENDING)], background=True)
            self._db.submission_responses.create_index([('form_id', ASCENDING)], background=True)

            self._db.platform_profile_payloads.create_index(
                [('submission_id', ASCENDING), ('platform_name', ASCENDING)],
                unique=True,
                background=True,
            )
            self._db.platform_profile_payloads.create_index([('form_id', ASCENDING)], background=True)

            self._db.score_breakdowns.create_index(
                [('submission_id', ASCENDING), ('formula_id', ASCENDING)],
                unique=True,
                background=True,
            )
            self._db.score_breakdowns.create_index([('form_id', ASCENDING)], background=True)

            self._indexes_initialized = True
        except PyMongoError as exc:
            logger.warning("MongoDB index creation notice: %s", exc)

    def health_check(self) -> dict:
        """Return MongoDB connectivity status for health diagnostics."""
        if self._is_memory:
            return {'configured': False, 'connected': True, 'mode': 'in-memory'}
        if self._client is None or self._db is None:
            return {'configured': False, 'connected': False}
        try:
            self._client.admin.command('ping')
            return {'configured': True, 'connected': True, 'database': self._db_name}
        except PyMongoError as exc:
            return {'configured': True, 'connected': False, 'error': str(exc)}


mongo_manager = MongoConnectionManager()
