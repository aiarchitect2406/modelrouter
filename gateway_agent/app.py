import streamlit as st
import asyncio
from google.adk.runners import InMemoryRunner
from google.genai import types
from agent import agent  # Import the agent we defined

st.set_page_config(page_title="AI Gateway Concierge", page_icon="🤖")

st.title("🤖 AI Gateway Concierge")
st.caption("Self-Service Onboarding & Admin Assistant")

# Initialize session state for chat history
if "messages" not in st.session_state:
    st.session_state.messages = []

session_id = "streamlit_session"
user_id = "streamlit_user"

async def send_message(user_input):
    async with InMemoryRunner(app_name="GatewayConcierge", agent=agent) as runner:
        try:
            await runner.session_service.create_session(
                app_name="GatewayConcierge",
                user_id=user_id,
                session_id=session_id
            )
        except Exception:
            pass # Already exists
            
        new_message = types.Content(
            role="user",
            parts=[types.Part.from_text(text=user_input)]
        )
        
        response_text = ""
        async for event in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=new_message
        ):
            if event.author == "GatewayConcierge" and event.content and event.content.parts:
                for part in event.content.parts:
                    if part.text:
                        response_text += part.text
                        
        return response_text

# Display chat messages
for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

# Chat input
if prompt := st.chat_input("How can I help you today?"):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        message_placeholder = st.empty()
        # Run the async function in the sync Streamlit app
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        response = loop.run_until_complete(send_message(prompt))
        message_placeholder.markdown(response)
        
        # Check if response looks like JSON (A2UI hint)
        import json
        try:
            data = json.loads(response)
            if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
                st.dataframe(data)
        except:
            pass
            
        st.session_state.messages.append({"role": "assistant", "content": response})
