"""Every operation carries the current session boundary."""
def session_scope(manager,state):
    return {'session_id':state.current_session_id}
