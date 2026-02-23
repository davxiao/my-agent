import os
import sys
import asyncio
import streamlit as st
import nest_asyncio

# Ensure the root project directory is in the Python path so we can import 'app.agent'
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from authlib.integrations.requests_client import OAuth2Session
from dotenv import load_dotenv

# Allow nested asyncio loops for Streamlit + ADK
nest_asyncio.apply()

# Load environment variables
load_dotenv()

# Configuration
OKTA_CLIENT_ID = os.environ.get("OKTA_CLIENT_ID")
OKTA_CLIENT_SECRET = os.environ.get("OKTA_CLIENT_SECRET")
# The issuer should strictly be your Okta Domain (e.g., https://dev-123.okta.com)
# We will append the correct /oauth2/v1/... endpoints directly to it.
raw_issuer = os.environ.get("OKTA_ISSUER", "")
OKTA_ISSUER = raw_issuer.replace("/oauth2/default", "").rstrip("/")
REDIRECT_URI = "http://localhost:8501/" # The default streamlit port

def get_auth_url():
    """Generates the Okta authorization URL."""
    client = OAuth2Session(
        OKTA_CLIENT_ID, 
        OKTA_CLIENT_SECRET, 
        scope="openid profile email", 
        redirect_uri=REDIRECT_URI
    )
    auth_url = f"{OKTA_ISSUER}/oauth2/v1/authorize"
    uri, state = client.create_authorization_url(auth_url)
    return uri, state

def get_token(authorization_response):
    """Exchanges the authorization code for an Okta token."""
    client = OAuth2Session(
        OKTA_CLIENT_ID, 
        OKTA_CLIENT_SECRET, 
        redirect_uri=REDIRECT_URI
    )
    token_url = f"{OKTA_ISSUER}/oauth2/v1/token"
    token = client.fetch_token(
        token_url, 
        authorization_response=authorization_response,
        grant_type="authorization_code"
    )
    return token

def get_user_info(token):
    """Fetches user information using the access token."""
    client = OAuth2Session(
        OKTA_CLIENT_ID, 
        OKTA_CLIENT_SECRET, 
        token=token
    )
    userinfo_url = f"{OKTA_ISSUER}/oauth2/v1/userinfo"
    resp = client.get(userinfo_url)
    resp.raise_for_status()
    return resp.json()

def render_chat(user_info, adk_app, session_service):
    user_id = user_info.get('sub', 'default_user')

    # Initialize Sidebar State
    if "session_id" not in st.session_state:
        st.session_state.session_id = None
    if "refresh_sessions" not in st.session_state:
        st.session_state.refresh_sessions = True
    if "sessions" not in st.session_state:
        st.session_state.sessions = []
        
    from google.adk.runners import Runner
    runner = Runner(app=adk_app, session_service=session_service)

    with st.sidebar:
        user_name = user_info.get('name', 'User')
        st.write(f"Welcome, **{user_name}**!")
        
        if st.button("Logout"):
            st.session_state.clear()
            st.rerun()
            
        st.header("Session Management")
        
        if st.button("🔄 Refresh Sessions"):
            st.session_state.refresh_sessions = True
            
        if st.session_state.refresh_sessions:
            try:
                # Need to use an async wrapper since the ADK sessions list methods are now all async natively
                async def _get_sessions():
                    resp = await session_service.list_sessions(app_name=adk_app.name, user_id=user_id)
                    return resp.sessions if hasattr(resp, "sessions") else resp
                st.session_state.sessions = asyncio.run(_get_sessions())
            except Exception as e:
                st.error(f"Failed to load sessions: {e}")
            st.session_state.refresh_sessions = False
            
        if st.button("➕ Create New Session"):
            async def _create_session():
                return await session_service.create_session(app_name=adk_app.name, user_id=user_id)
            new_sess = asyncio.run(_create_session())
            st.success(f"Created new session: {new_sess.id}")
            st.session_state.session_id = new_sess.id
            st.session_state.refresh_sessions = True
            st.rerun()
            
        if st.session_state.sessions:
            st.subheader("Available Sessions")
            for i, session in enumerate(st.session_state.sessions):
                sess_id = session.id
                last_update_str = "Unknown"
                if getattr(session, "last_update_time", None):
                    import datetime
                    last_update_str = datetime.datetime.fromtimestamp(session.last_update_time).strftime('%m/%d %H:%M')
                
                col1, col2 = st.columns([3, 1])
                with col1:
                    if st.button(f"📝 {sess_id[:8]}... ({last_update_str})", key=f"select_{sess_id}"):
                        st.session_state.session_id = sess_id
                        st.rerun()
                with col2:
                    if st.button("🗑️", key=f"delete_{sess_id}", help="Delete session"):
                        async def _delete_session(sid):
                            await session_service.delete_session(app_name=adk_app.name, user_id=user_id, session_id=sid)
                        asyncio.run(_delete_session(sess_id))
                        st.success("Session deleted!")
                        if st.session_state.session_id == sess_id:
                            st.session_state.session_id = None
                        st.session_state.refresh_sessions = True
                        st.rerun()
        else:
            st.info("No sessions found. Create a new session to start chatting!")

    st.markdown("---")
    
    # Main chat interface
    if st.session_state.session_id:
        st.subheader(f"Chat Session: {st.session_state.session_id}")
        
        async def _get_session_details(sid):
            return await session_service.get_session(app_name=adk_app.name, user_id=user_id, session_id=sid)
            
        session_details = asyncio.run(_get_session_details(st.session_state.session_id))
        
        if session_details:
            # Display history natively from the ADK events queue attached to the Session
            if not session_details.events:
                st.info("No conversation history yet. Start by sending a message!")
            else:
                for event in session_details.events:
                    # Look at agent's response content
                    if hasattr(event, "content") and event.content:
                        content_str = "".join([(getattr(p, "text", None) or "") for p in event.content.parts])
                        if content_str.strip():
                            with st.chat_message("assistant"):
                                st.write(content_str)
                    elif hasattr(event, "agent_message") and event.agent_message:
                        content_str = "".join([(getattr(p, "text", None) or "") for p in event.agent_message.parts])
                        if content_str.strip():
                            with st.chat_message("assistant"):
                                st.write(content_str)
                    
                    # Look at new_message (user query)
                    elif hasattr(event, "new_message") and event.new_message:
                        content_str = "".join([(getattr(p, "text", None) or "") for p in event.new_message.parts])
                        if content_str.strip():
                            with st.chat_message("user"):
                                st.write(content_str)
            
            # Interactive chat input box
            user_input = st.chat_input("Ask a question...")
            if user_input:
                with st.chat_message("user"):
                    st.write(user_input)

                with st.chat_message("assistant"):
                    with st.spinner("Thinking..."):
                        async def run_agent():
                            from google.genai import types
                            response_text = ""
                            async for e in runner.run_async(
                                user_id=user_id,
                                session_id=st.session_state.session_id, 
                                new_message=types.Content(role='user', parts=[types.Part.from_text(text=user_input)])
                            ):
                                if hasattr(e, "content") and e.content:
                                    for part in e.content.parts:
                                        if getattr(part, "text", None):
                                            response_text += part.text
                                elif getattr(e, "agent_message", None):
                                    for part in e.agent_message.parts:
                                        if getattr(part, "text", None):
                                            response_text += part.text
                            return response_text
                        
                        try:
                            response_text = asyncio.run(run_agent())
                            st.write(response_text)
                            st.rerun()  # Refresh so history picks up the generated database record properly
                        except Exception as e:
                            st.error(f"Error communicating with agent: {e}")
        else:
            st.error("Could not load session details. Please try refreshing or creating a new session.")
    else:
        st.info("👈 Please select or create a session from the sidebar to start chatting.")


def main():
    st.set_page_config(page_title="My Agent", page_icon="🤖", layout="wide")
    st.title("My Agent - Protected by Okta")

    import sys
    import importlib
    import app.agent
    # Force reload the entire ADK agent app graph so Google GenAI SDK doesn't reuse old asyncio loops!
    importlib.reload(app.agent)
    adk_app = app.agent.app
    
    from google.adk.sessions import InMemorySessionService
    
    if "session_service" not in st.session_state:
        st.session_state.session_service = InMemorySessionService()

    # If already logged in, render chat directly
    if "user_info" in st.session_state:
        render_chat(st.session_state['user_info'], adk_app, st.session_state.session_service)
    else:
        # Check if we are redirected back from Okta with a code
        query_params = st.query_params
        if "code" in query_params:
            with st.spinner("Authenticating..."):
                try:
                    auth_resp_url = st.query_params.to_dict()
                    full_url = f"{REDIRECT_URI}?" + "&".join(f"{k}={v}" for k, v in auth_resp_url.items())

                    # Exchange code for token
                    token = get_token(full_url)
                    
                    # Fetch user info
                    user_info = get_user_info(token)
                    
                    # Store in session state
                    st.session_state["token"] = token
                    st.session_state["user_info"] = user_info
                    
                    # Clear query params so we don't try to authenticate again on reload
                    st.query_params.clear()
                    st.rerun()

                except Exception as e:
                    st.error(f"Authentication failed: {e}")
                    if st.button("Try Again"):
                        st.query_params.clear()
                        st.rerun()
        else:
            # Show login button
            st.info("Please sign in to access the agent.")
            if OKTA_CLIENT_ID and OKTA_CLIENT_SECRET and OKTA_ISSUER:
                auth_url, state = get_auth_url()
                st.session_state["oauth_state"] = state
                st.markdown(f'<a href="{auth_url}" target="_self"><button style="background-color:#007bff;color:white;padding:10px 20px;border:none;border-radius:5px;cursor:pointer;">Login with Okta</button></a>', unsafe_allow_html=True)
            else:
                st.warning("Okta configuration is missing. Please check your `.env` file.")

if __name__ == "__main__":
    main()
