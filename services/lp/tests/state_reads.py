"""Answer read_packed_state's two queries from a packed state, as Postgres would."""
try:
    from services.lp.src.lp_state_storage import MARKER
except ImportError:
    from lp_state_storage import MARKER

PROJECTION = 'SELECT data - %s'
PAYLOAD = "SELECT data->%s->>'payload'"


def is_state_read(sql):
    return sql.startswith(PROJECTION) or sql.startswith(PAYLOAD)


def answer(sql, params, packed, *rest):
    """Row for one of the two state queries (None when the payload is gone)."""
    meta = packed.get(MARKER)
    if sql.startswith(PROJECTION):
        data = {key: value for key, value in packed.items() if key != MARKER}
        return (data, None if meta is None else {k: v for k, v in meta.items() if k != 'payload'}, *rest)
    if sql.startswith(PAYLOAD):
        return (meta['payload'],) if meta and params[2] == meta['gzip_sha256'] else None
    raise AssertionError('not a state read: ' + sql)
