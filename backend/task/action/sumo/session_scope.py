"""Optional capability keeps external Action test doubles/backends compatible."""
def session_scope(manager,state):
    return {'session_id':state.current_session_id} if getattr(manager,'supports_sessions',False) else {}
