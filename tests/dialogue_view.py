"""Read only the assistant Markdown published by the model."""


import json


async def browser_reply(response):
    assert response.headers['content-type'].startswith('text/event-stream')
    for frame in (await response.text()).split('\n\n'):
        if frame.startswith('event: error'):
            raise AssertionError(frame)
        if frame.startswith('event: final'):
            return json.loads(frame.splitlines()[1].removeprefix('data: '))
    raise AssertionError('missing final chat event')


def response_text(reply):
    return '\n'.join(message.get('text') or '' for message in reply['messages'])


def confirmed_preview(reply):
    last = reply['messages'][-1]
    return (last.get('interaction') or {}).get('kind') == 'confirm' and bool(last.get('text'))


def event_seen(reply, event):
    return any(event in (message.get('interaction') or {}).get('events', []) for message in reply['messages'])
