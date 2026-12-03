import logging
from sqlalchemy import inspect, text

logger = logging.getLogger(__name__)

_DEPRECATED_TABLES = ('submission_values', 'field_options', 'form_fields')
_DEPRECATED_COLUMNS = (
    ('platform_profiles', 'raw_data'),
    ('calculated_scores', 'breakdown_json'),
)


def _compile_default_clause(column, dialect_name: str) -> str:
    """Build a safe SQL DEFAULT clause for newly added columns with scalar defaults."""
    if column.default is None or not column.default.is_scalar:
        return ""

    arg = column.default.arg
    if isinstance(arg, bool):
        if dialect_name == 'postgresql':
            return f" DEFAULT {'TRUE' if arg else 'FALSE'}"
        return f" DEFAULT {1 if arg else 0}"
    if isinstance(arg, (int, float)):
        return f" DEFAULT {arg}"
    if isinstance(arg, str):
        escaped = arg.replace("'", "''")
        return f" DEFAULT '{escaped}'"
    return ""


def ensure_relational_schema_columns(app, db) -> None:
    """
    Idempotently synchronize fixed-schema relational tables in Neon/SQLite:
      1. Add any newly added model columns to existing tables.
      2. Remove legacy dynamic tables/columns that now live exclusively in MongoDB.
    """
    try:
        engine = db.engine
        inspector = inspect(engine)
        existing_tables = set(inspector.get_table_names())
        dialect_name = engine.dialect.name
        preparer = engine.dialect.identifier_preparer

        # 1. Add missing columns on active fixed-schema tables
        for table in db.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue

            existing_cols = {c['name'] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing_cols:
                    continue

                col_type_sql = column.type.compile(dialect=engine.dialect)
                default_sql = _compile_default_clause(column, dialect_name)
                table_sql = preparer.quote(table.name)
                col_sql = preparer.quote(column.name)

                if dialect_name == 'postgresql':
                    ddl = f"ALTER TABLE {table_sql} ADD COLUMN IF NOT EXISTS {col_sql} {col_type_sql}{default_sql}"
                else:
                    ddl = f"ALTER TABLE {table_sql} ADD COLUMN {col_sql} {col_type_sql}{default_sql}"

                with engine.begin() as conn:
                    conn.execute(text(ddl))

                app.logger.info("Schema sync: added missing column %s.%s (%s)", table.name, column.name, col_type_sql)

        # 2. Drop deprecated variable-schema tables/columns moved to MongoDB
        if dialect_name == 'postgresql':
            for legacy_table in _DEPRECATED_TABLES:
                if legacy_table in existing_tables:
                    with engine.begin() as conn:
                        conn.execute(text(f"DROP TABLE IF EXISTS {preparer.quote(legacy_table)} CASCADE"))
                    app.logger.info("Schema sync: dropped deprecated table %s", legacy_table)

            for table_name, col_name in _DEPRECATED_COLUMNS:
                if table_name in existing_tables:
                    existing_cols = {c['name'] for c in inspector.get_columns(table_name)}
                    if col_name in existing_cols:
                        with engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE {preparer.quote(table_name)} DROP COLUMN IF EXISTS {preparer.quote(col_name)}"))
                        app.logger.info("Schema sync: dropped deprecated column %s.%s", table_name, col_name)
    except Exception as exc:
        logger.warning("Relational schema column sync notice: %s", exc)
