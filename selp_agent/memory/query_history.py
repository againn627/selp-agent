"""主动历史查询记录，直接读取现有调用记录，不另建记忆任务表。"""

QUERY_CALL = """m.kind='tool_call' AND (
    m.tool_name IN ('history_search', 'read_conversation_turns', 'read_call_records')
    OR (m.tool_name='call_agent' AND
        json_extract(CASE WHEN json_valid(m.tool_args_json) THEN m.tool_args_json ELSE '{}' END,
                     '$.agent_type')='history'))"""
# 重试会复用 tool_call_id，必须同时匹配 run / attempt，避免取到另一次结果。
RESULT_JOIN = """LEFT JOIN messages r ON r.id=(
    SELECT id FROM messages WHERE session_id=m.session_id AND kind='tool_result'
    AND tool_call_id=m.tool_call_id AND tool_name=m.tool_name AND id>m.id
    AND run_id IS m.run_id AND attempt_no=m.attempt_no ORDER BY id LIMIT 1)"""


def list_queries(store, before: int, limit: int) -> dict:
    rows = store.fetchall(f"""
        SELECT m.id, m.session_id, s.title AS session_title,
               SUBSTR(COALESCE(json_extract(
                   CASE WHEN json_valid(m.tool_args_json) THEN m.tool_args_json ELSE '{{}}' END, '$.task'),
                   json_extract(CASE WHEN json_valid(m.tool_args_json) THEN m.tool_args_json ELSE '{{}}' END, '$.query'),
                   '读取历史记录'), 1, 2000) AS task, m.created_at,
               r.code, r.id AS result_id, COALESCE(r.sub_session_id, m.sub_session_id) AS sub_session_id,
               sub.status AS sub_status,
               COALESCE(sub.status, run.status, 'stopped') AS execution_status
        FROM messages m JOIN sessions s ON s.id=m.session_id
        {RESULT_JOIN}
        LEFT JOIN sub_sessions sub ON sub.id=COALESCE(r.sub_session_id, m.sub_session_id)
        LEFT JOIN runs run ON run.id=m.run_id
        WHERE {QUERY_CALL} AND (?=0 OR m.id<?)
        ORDER BY m.id DESC LIMIT ?
    """, (before, before, limit + 1))
    records = []
    for row in rows[:limit]:
        item = dict(row)
        result_id, code, sub_status = item.pop('result_id'), item.pop('code'), item.pop('sub_status')
        if sub_status == 'running':
            item['status'] = 'running'
        elif result_id is not None:
            item['status'] = 'stopped' if code == 'CANCELLED' else 'success' if code == 'OK' else 'error'
        else:
            item['status'] = 'running' if item['execution_status'] in ('running', 'paused', 'waiting') else 'stopped'
        item.pop('execution_status')
        records.append(item)
    return {'records': records, 'has_more': len(rows) > limit}


def query_steps(store, record_id: int, after: int, limit: int) -> dict | None:
    call = store.fetchone(f"SELECT m.* FROM messages m WHERE m.id=? AND {QUERY_CALL}", (record_id,))
    if call is None:
        return None
    result = store.fetchone(f"SELECT r.* FROM messages m {RESULT_JOIN} WHERE m.id=?", (record_id,))
    sub_id = (result['sub_session_id'] if result else None) or call['sub_session_id']
    if sub_id:
        rows = store.fetchall("""
            SELECT id, kind, created_at, tool_call_id, SUBSTR(content, 1, 12000) AS content, LENGTH(content) AS content_chars,
                   tool_name, SUBSTR(tool_args_json, 1, 12000) AS tool_args_json,
                   LENGTH(tool_args_json) AS args_chars, code
            FROM sub_messages WHERE sub_session_id=? AND id>? ORDER BY id LIMIT ?
        """, (sub_id, after, limit + 1))
    else:
        rows = [row for row in (call, result) if row and row['id'] is not None and row['id'] > after]
    steps = []
    for row in rows[:limit]:
        content = row['content'] or ''
        total = row['content_chars'] if 'content_chars' in row.keys() else len(content)
        args = row['tool_args_json'] or ''
        args_total = row['args_chars'] if 'args_chars' in row.keys() else len(args)
        steps.append({'id': row['id'], 'kind': row['kind'], 'content': content[:12000],
                      'created_at': row['created_at'], 'tool_call_id': row['tool_call_id'],
                      'tool_name': row['tool_name'], 'tool_args_json': args[:12000],
                      'code': row['code'], 'truncated': total > 12000 or args_total > 12000})
    outcome = (result['content'] or '')[:12000] if result and result['id'] is not None else ''
    return {'steps': steps, 'has_more': len(rows) > limit, 'outcome': outcome}
