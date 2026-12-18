"""The conversation list: opening the page, opening, starting and deleting conversations.

Every handler that changes the open conversation returns the same five values, in the order of
`conversation` in app.py: the chat, the thread id, the turns, the header and the sidebar list.
"""

import gradio as gr

import auth
import settings
from api import client
from api.client import AuthenticationRequired, BackendUnavailable, ConversationNotFound
from api.models import Turn
from contracts import messages, page


def active_session(request: gr.Request | None) -> auth.UserSession | None:
    """Returns the verified server-side session for this Gradio request, or None."""
    return auth.session_from_request(request)


def require_token(request: gr.Request | None) -> tuple[auth.UserSession | None, bool]:
    """Checks whether the request is authorized to call the backend.

    Returns:
        `(session, allowed)`. When Cognito is configured, `allowed` is True only with a valid,
        non-expired server-side session. In unauthenticated local test mode, `allowed` is True
        with `session=None`.
    """
    session = active_session(request)
    if settings.cognito_configured() and session is None:
        return None, False
    return session, True


def invalidate_session(session: auth.UserSession | None) -> None:
    """Drops a server-side session after the backend rejects its token with 401."""
    if session is not None:
        auth.sessions.delete_session(session.session_id)


def _call_kwargs(session: auth.UserSession | None) -> dict:
    return {"bearer_token": session.access_token} if session is not None else {}


def header_for(turns: list[Turn], online: bool | None = True) -> str:
    """The line above the chat: the first question, and the field last saved in memory."""
    field = next((turn.field_id for turn in reversed(turns) if turn.field_id), None)
    return page.header(turns[0].message if turns else None, field, online)


def thread_list(selected: str | None, session: auth.UserSession | None = None):
    """The sidebar's conversations, freshly loaded, with one selected. Unchanged if the backend is down."""
    try:
        items = client.agrivibe.list_threads(**_call_kwargs(session))
        return gr.Radio(choices=page.thread_choices(items), value=selected)
    except AuthenticationRequired:
        invalidate_session(session)
        return gr.Radio(choices=[], value=None)
    except BackendUnavailable:
        return gr.skip()


def _chat_output(history: list[dict], session: auth.UserSession | None):
    """Updates the Chatbot's greeting placeholder for the signed-in Cognito user."""
    if session is None:
        return history
    return gr.update(value=history, placeholder=page.greeting(session.display_name))


def opened(thread_id: str, session: auth.UserSession | None = None):
    """One saved conversation, loaded from the backend."""
    thread = client.agrivibe.get_thread(thread_id, **_call_kwargs(session))
    return (
        _chat_output(messages.chat_messages(thread.history), session),
        thread_id,
        thread.history,
        header_for(thread.history),
        thread_list(thread_id, session),
    )


def fresh(request: gr.Request | None = None, *, session: auth.UserSession | None = None):
    """A new, empty conversation. The backend still remembers the farmer's field from earlier ones."""
    if session is None:
        session, allowed = require_token(request)
        if not allowed:
            gr.Warning("Please sign in to start a conversation.")
            return [], None, [], header_for([]), gr.Radio(choices=[], value=None)
    return _chat_output([], session), None, [], header_for([]), thread_list(None, session)


def _profile_markdown(session: auth.UserSession | None):
    if session is not None:
        return gr.Markdown(page.farmer(session.display_name, session.sub, authenticated=True), visible=True)
    if settings.cognito_configured():
        return gr.Markdown("", visible=False)
    return gr.Markdown(page.farmer(settings.FARMER_NAME, settings.FARMER_ID), visible=True)


def on_load(request: gr.Request):
    """Fills the page when it opens, enforcing Cognito authentication when configured.

    Returns:
        `(alert, *conversation, farmer_profile, composer)` when called from app.py, or
        for backwards-compatible unpacking the first six elements are `(alert, *conversation)`.
    """
    session, allowed = require_token(request)
    if not allowed:
        prompt = gr.Markdown(page.login_prompt(), visible=True)
        return (
            prompt,
            [],
            None,
            [],
            header_for([], online=None),
            gr.Radio(choices=[], value=None),
            _profile_markdown(None),
            gr.Textbox(interactive=False, placeholder="Sign in to ask about your paddy field…"),
        )

    profile = _profile_markdown(session)
    composer = gr.Textbox(interactive=True, placeholder="Ask about your paddy field…")
    url_thread_id = request.query_params.get("thread") or None
    if not client.agrivibe.is_up():
        offline = gr.Markdown(page.offline_alert(settings.API), visible=True)
        # Keep the URL's thread: once the backend is back, a reload reopens the conversation.
        return offline, _chat_output([], session), url_thread_id, [], header_for([], online=False), gr.skip(), profile, composer
    if url_thread_id:
        try:
            return gr.Markdown(visible=False), *opened(url_thread_id, session), profile, composer
        except AuthenticationRequired:
            invalidate_session(session)
            return (
                gr.Markdown(page.login_prompt(), visible=True),
                [],
                None,
                [],
                header_for([], online=None),
                gr.Radio(choices=[], value=None),
                _profile_markdown(None),
                gr.Textbox(interactive=False, placeholder="Sign in to ask about your paddy field…"),
            )
        except BackendUnavailable:  # deleted, or never existed: start fresh, and the URL drops it
            pass
    return gr.Markdown(visible=False), *fresh(session=session), profile, composer


def open_thread(thread_id: str | None, request: gr.Request | None = None):
    """Opens the conversation picked in the sidebar."""
    if not thread_id:
        return (gr.skip(),) * 5
    session, allowed = require_token(request)
    if not allowed:
        gr.Warning("Your session has expired. Please sign in again.")
        return [], None, [], header_for([]), gr.Radio(choices=[], value=None)
    try:
        return opened(thread_id, session)
    except AuthenticationRequired as error:
        invalidate_session(session)
        gr.Warning(str(error))
        return [], None, [], header_for([]), gr.Radio(choices=[], value=None)
    except BackendUnavailable as error:
        gr.Warning(str(error))
        return fresh(session=session)


def delete_thread(thread_id: str | None, active_thread_id: str | None = None, request: gr.Request | None = None):
    """Deletes one conversation, after the browser asked the farmer to confirm.

    Clears the chat when the deleted conversation is the active one; keeps the active
    conversation open when a different conversation is deleted.
    """
    if not thread_id:
        return (gr.skip(),) * 5
    session, allowed = require_token(request)
    if not allowed:
        gr.Warning("Your session has expired. Please sign in again.")
        return (gr.skip(),) * 5
    try:
        client.agrivibe.delete_thread(thread_id, **_call_kwargs(session))
    except ConversationNotFound:
        pass  # already gone
    except AuthenticationRequired as error:
        invalidate_session(session)
        gr.Warning(str(error))
        return (gr.skip(),) * 5
    except BackendUnavailable as error:
        gr.Warning(str(error))
        return (gr.skip(),) * 5
    gr.Info("Conversation deleted.")
    if active_thread_id and active_thread_id != thread_id:
        return gr.skip(), gr.skip(), gr.skip(), gr.skip(), thread_list(active_thread_id, session)
    return fresh(session=session)
