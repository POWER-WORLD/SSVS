import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pymongo import UpdateOne
from pymongo.errors import PyMongoError
from .mongo_client import mongo_manager

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DynamicDocumentRepository:
    """
    Unified MongoDB repository for variable-schema documents whose structure
    changes per form, per platform, or per evaluation formula:
      1. form_schemas: Dynamic form field definitions, options, validation & conditional rules
      2. submission_responses: Dynamic per-form student submission answers
      3. platform_profile_payloads: Variable-schema raw JSON payloads from 13+ coding platforms
      4. score_breakdowns: Dynamic formula evaluation breakdowns per submission
    """

    # ------------------------------------------------------------------
    # 1. Dynamic Form Schemas
    # ------------------------------------------------------------------
    @staticmethod
    def save_form_schema(form_id: int, form_uuid: str, fields: List[Dict[str, Any]]) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            db.form_schemas.update_one(
                {'form_id': int(form_id)},
                {
                    '$set': {
                        'form_id': int(form_id),
                        'form_uuid': str(form_uuid),
                        'fields': fields,
                        'field_count': len(fields),
                        'updated_at': _utc_now(),
                    }
                },
                upsert=True,
            )
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB save_form_schema failed for form %s: %s", form_id, exc)
            return False

    @staticmethod
    def get_form_schema(form_id: int) -> Optional[List[Dict[str, Any]]]:
        db = mongo_manager.get_database()
        if db is None:
            return None
        try:
            doc = db.form_schemas.find_one({'form_id': int(form_id)}, {'_id': 0, 'fields': 1})
            if doc and isinstance(doc.get('fields'), list):
                return doc['fields']
            return None
        except PyMongoError as exc:
            logger.warning("MongoDB get_form_schema failed for form %s: %s", form_id, exc)
            return None

    @staticmethod
    def delete_form_schema(form_id: int) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            db.form_schemas.delete_one({'form_id': int(form_id)})
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB delete_form_schema failed for form %s: %s", form_id, exc)
            return False

    # ------------------------------------------------------------------
    # 2. Dynamic Submission Responses (Variable Custom Fields)
    # ------------------------------------------------------------------
    @staticmethod
    def save_submission_responses(
        submission_id: int,
        submission_uuid: str,
        form_id: int,
        answers: Dict[str, Any],
        field_snapshots: List[Dict[str, Any]],
    ) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            db.submission_responses.update_one(
                {'submission_id': int(submission_id)},
                {
                    '$set': {
                        'submission_id': int(submission_id),
                        'submission_uuid': str(submission_uuid),
                        'form_id': int(form_id),
                        'answers': answers,
                        'field_snapshots': field_snapshots,
                        'updated_at': _utc_now(),
                    }
                },
                upsert=True,
            )
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB save_submission_responses failed for submission %s: %s", submission_id, exc)
            return False

    @staticmethod
    def get_submission_responses(submission_id: int) -> Optional[Dict[str, Any]]:
        db = mongo_manager.get_database()
        if db is None:
            return None
        try:
            return db.submission_responses.find_one(
                {'submission_id': int(submission_id)},
                {'_id': 0, 'answers': 1, 'field_snapshots': 1},
            )
        except PyMongoError as exc:
            logger.warning("MongoDB get_submission_responses failed for submission %s: %s", submission_id, exc)
            return None

    @staticmethod
    def get_submission_responses_batch(submission_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        db = mongo_manager.get_database()
        if db is None or not submission_ids:
            return {}
        try:
            clean_ids = [int(sid) for sid in submission_ids]
            cursor = db.submission_responses.find(
                {'submission_id': {'$in': clean_ids}},
                {'_id': 0, 'submission_id': 1, 'answers': 1, 'field_snapshots': 1},
            )
            return {doc['submission_id']: doc for doc in cursor}
        except PyMongoError as exc:
            logger.warning("MongoDB get_submission_responses_batch failed: %s", exc)
            return {}

    @staticmethod
    def delete_submission_responses(submission_id: int) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            db.submission_responses.delete_one({'submission_id': int(submission_id)})
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB delete_submission_responses failed for submission %s: %s", submission_id, exc)
            return False

    # ------------------------------------------------------------------
    # 3. Dynamic Platform Raw Payloads (13+ Coding Platforms)
    # ------------------------------------------------------------------
    @staticmethod
    def save_platform_payloads(
        submission_id: int,
        submission_uuid: str,
        form_id: int,
        payloads: List[Dict[str, Any]],
    ) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            sub_id = int(submission_id)
            db.platform_profile_payloads.delete_many({'submission_id': sub_id})
            if not payloads:
                return True
            now = _utc_now()
            docs = [
                {
                    'submission_id': sub_id,
                    'submission_uuid': str(submission_uuid),
                    'form_id': int(form_id),
                    'platform_name': str(p['platform_name']).lower(),
                    'username': p.get('username', ''),
                    'extraction_status': p.get('extraction_status', 'success'),
                    'raw_data': p.get('raw_data') or {},
                    'extracted_at': now,
                }
                for p in payloads
                if p.get('platform_name')
            ]
            if docs:
                db.platform_profile_payloads.insert_many(docs, ordered=False)
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB save_platform_payloads failed for submission %s: %s", submission_id, exc)
            return False

    @staticmethod
    def get_platform_payloads(submission_id: int) -> Dict[str, Dict[str, Any]]:
        db = mongo_manager.get_database()
        if db is None:
            return {}
        try:
            cursor = db.platform_profile_payloads.find(
                {'submission_id': int(submission_id)},
                {'_id': 0, 'platform_name': 1, 'raw_data': 1},
            )
            return {
                str(doc['platform_name']).lower(): (doc.get('raw_data') or {})
                for doc in cursor
                if doc.get('platform_name')
            }
        except PyMongoError as exc:
            logger.warning("MongoDB get_platform_payloads failed for submission %s: %s", submission_id, exc)
            return {}

    @staticmethod
    def get_platform_payloads_batch(submission_ids: List[int]) -> Dict[int, Dict[str, Dict[str, Any]]]:
        db = mongo_manager.get_database()
        if db is None or not submission_ids:
            return {}
        try:
            clean_ids = [int(sid) for sid in submission_ids]
            cursor = db.platform_profile_payloads.find(
                {'submission_id': {'$in': clean_ids}},
                {'_id': 0, 'submission_id': 1, 'platform_name': 1, 'raw_data': 1},
            )
            result: Dict[int, Dict[str, Dict[str, Any]]] = {}
            for doc in cursor:
                sid = doc.get('submission_id')
                pname = str(doc.get('platform_name') or '').lower()
                if sid is not None and pname:
                    result.setdefault(sid, {})[pname] = doc.get('raw_data') or {}
            return result
        except PyMongoError as exc:
            logger.warning("MongoDB get_platform_payloads_batch failed: %s", exc)
            return {}

    @staticmethod
    def delete_platform_payloads(submission_id: int) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            db.platform_profile_payloads.delete_many({'submission_id': int(submission_id)})
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB delete_platform_payloads failed for submission %s: %s", submission_id, exc)
            return False

    # ------------------------------------------------------------------
    # 4. Dynamic Score Breakdowns
    # ------------------------------------------------------------------
    @staticmethod
    def save_score_breakdown(
        submission_id: int,
        form_id: int,
        formula_id: int,
        breakdown: Dict[str, Any],
    ) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            db.score_breakdowns.update_one(
                {'submission_id': int(submission_id), 'formula_id': int(formula_id)},
                {
                    '$set': {
                        'submission_id': int(submission_id),
                        'form_id': int(form_id),
                        'formula_id': int(formula_id),
                        'breakdown': breakdown or {},
                        'calculated_at': _utc_now(),
                    }
                },
                upsert=True,
            )
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB save_score_breakdown failed for submission %s: %s", submission_id, exc)
            return False

    @staticmethod
    def save_score_breakdowns_batch(items: List[Dict[str, Any]]) -> bool:
        db = mongo_manager.get_database()
        if db is None or not items:
            return False
        try:
            now = _utc_now()
            ops = [
                UpdateOne(
                    {'submission_id': int(item['submission_id']), 'formula_id': int(item['formula_id'])},
                    {
                        '$set': {
                            'submission_id': int(item['submission_id']),
                            'form_id': int(item['form_id']),
                            'formula_id': int(item['formula_id']),
                            'breakdown': item.get('breakdown') or {},
                            'calculated_at': now,
                        }
                    },
                    upsert=True,
                )
                for item in items
            ]
            if ops:
                db.score_breakdowns.bulk_write(ops, ordered=False)
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB save_score_breakdowns_batch failed: %s", exc)
            return False

    @staticmethod
    def get_score_breakdown(submission_id: int, formula_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        db = mongo_manager.get_database()
        if db is None:
            return None
        try:
            query: Dict[str, Any] = {'submission_id': int(submission_id)}
            if formula_id is not None:
                query['formula_id'] = int(formula_id)
            doc = db.score_breakdowns.find_one(query, {'_id': 0, 'breakdown': 1}, sort=[('calculated_at', -1)])
            if doc and isinstance(doc.get('breakdown'), dict):
                return doc['breakdown']
            return None
        except PyMongoError as exc:
            logger.warning("MongoDB get_score_breakdown failed for submission %s: %s", submission_id, exc)
            return None

    @staticmethod
    def get_score_breakdowns_batch(submission_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        db = mongo_manager.get_database()
        if db is None or not submission_ids:
            return {}
        try:
            clean_ids = [int(sid) for sid in submission_ids]
            cursor = db.score_breakdowns.find(
                {'submission_id': {'$in': clean_ids}},
                {'_id': 0, 'submission_id': 1, 'breakdown': 1, 'calculated_at': 1},
            ).sort('calculated_at', 1)
            result: Dict[int, Dict[str, Any]] = {}
            for doc in cursor:
                sid = doc.get('submission_id')
                if sid is not None and isinstance(doc.get('breakdown'), dict):
                    result[sid] = doc['breakdown']
            return result
        except PyMongoError as exc:
            logger.warning("MongoDB get_score_breakdowns_batch failed: %s", exc)
            return {}

    @staticmethod
    def delete_score_breakdowns_for_form(form_id: int) -> bool:
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            db.score_breakdowns.delete_many({'form_id': int(form_id)})
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB delete_score_breakdowns_for_form failed for form %s: %s", form_id, exc)
            return False

    @staticmethod
    def delete_submission_documents(submission_id: int) -> bool:
        """Delete all MongoDB dynamic documents associated with a submission."""
        db = mongo_manager.get_database()
        if db is None:
            return False
        try:
            sid = int(submission_id)
            db.submission_responses.delete_one({'submission_id': sid})
            db.platform_profile_payloads.delete_many({'submission_id': sid})
            db.score_breakdowns.delete_many({'submission_id': sid})
            return True
        except PyMongoError as exc:
            logger.warning("MongoDB delete_submission_documents failed for submission %s: %s", submission_id, exc)
            return False

