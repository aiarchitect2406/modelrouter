import streamlit as st
import asyncio
from google.adk.runners import InMemoryRunner
from google.genai import types
from agent import agent  # Import the agent

st.set_page_config(page_title="AI Gateway Platform Hub", page_icon="🛡️", layout="wide")

st.title("🛡️ AI Gateway Platform Hub")
st.caption("Platform Engineer Control Plane")

# Initialize session state for chat history
if "messages" not in st.session_state:
    st.session_state.messages = [
        {
            "role": "assistant", 
            "content": "Hello! I am your AI Assistant. I can help you with complex administrative tasks, query logs, or guide you through platform operations."
        }
    ]

session_id = "streamlit_session"
user_id = "streamlit_user"

tab1, tab2, tab3, tab4 = st.tabs(["👥 Team Onboarding", "⚙️ Manage Teams", "🏗️ Platform Ops", "🤖 AI Assistant"])

# --- Tab 1: Onboarding ---
with tab1:
    st.header("Onboard New Team")
    st.markdown("Use this form to quickly register a new team or application.")
    with st.form("onboard_form"):
        identity = st.text_input("Identity (Email or Service Account)")
        tenant = st.text_input("Tenant (Team Name)")
        models = st.multiselect("Allowed Models", ["gemini-2.5-flash", "gemini-2.5-pro", "claude-3-sonnet"], default=["gemini-2.5-flash"])
        rpm = st.number_input("Rate Limit (RPM)", min_value=1, value=20)
        tpm = st.number_input("Rate Limit (TPM)", min_value=1000, value=100000)
        
        submit = st.form_submit_button("Onboard Team")
        if submit:
             if not identity or not tenant:
                 st.error("Identity and Tenant are required!")
             else:
                 prompt = f"Please create an app registration for identity '{identity}', tenant '{tenant}', allowed models {models}, rate limits {rpm} RPM and {tpm} TPM."
                 st.session_state.assistant_prompt = prompt
                 st.success(f"Triggered onboarding for {identity} in AI Assistant! Switch to the AI Assistant tab to see progress.")

# --- Tab 2: Manage Teams ---
with tab2:
    st.header("Manage Registered Teams")
    st.markdown("Search and manage existing team configurations.")
    search_identity = st.text_input("Search by Identity")
    if st.button("Search"):
        if search_identity:
            st.session_state.assistant_prompt = f"Can you show me the configuration for '{search_identity}'?"
            st.success("Searching via AI Assistant...")
            
    st.info("Tip: You can also ask the AI Assistant to list all teams or delete a team.")

# --- Tab 3: Platform Ops ---
with tab3:
    st.header("Infrastructure Operations")
    st.markdown("Run Terraform commands to manage the platform infrastructure.")
    
    st.subheader("Optional Variables")
    enable_redis = st.checkbox("Enable Redis Rate Limiting", value=False)
    enable_model_armor = st.checkbox("Enable Model Armor", value=False)
    direct_http_mode = st.checkbox("Direct HTTP Mode (Dev/Test)", value=False)
    create_alb = st.checkbox("Create Cloud ALB", value=True)
    skip_iap_verification = st.checkbox("Skip IAP Verification (Dev/Test)", value=False)
    region = st.text_input("GCP Region", value="us-central1")
    
    col1, col2 = st.columns(2)
    
    # Construct var string
    var_args = []
    if enable_redis:
        var_args.append("-var enable_redis=true")
    if enable_model_armor:
        var_args.append("-var enable_model_armor=true")
    if direct_http_mode:
        var_args.append("-var direct_http_mode=true")
    if not create_alb:
        var_args.append("-var create_alb=false")
    if skip_iap_verification:
        var_args.append("-var skip_iap_verification=true")
    if region != "us-central1":
        var_args.append(f"-var region={region}")
        
    var_str = " ".join(var_args)
    
    if col1.button("Run Terraform Plan"):
        prompt = "Can you run a terraform plan?"
        if var_str:
            prompt = f"Can you run a terraform plan with variables: {var_str}?"
        st.session_state.assistant_prompt = prompt
        st.success("Triggered Terraform Plan in AI Assistant!")
        
    if col2.button("Run Terraform Apply"):
        prompt = "Can you run a terraform apply?"
        if var_str:
            prompt = f"Can you run a terraform apply with variables: {var_str}?"
        st.session_state.assistant_prompt = prompt
        st.success("Triggered Terraform Apply in AI Assistant!")

# --- Tab 4: AI Assistant Chat ---
with tab4:
    st.header("AI Assistant")
    st.markdown("Ask questions, query logs, or perform complex tasks.")
    
    # Display chat messages
    for idx, message in enumerate(st.session_state.messages):
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            
            # A2UI Rendering for assistant messages
            if message["role"] == "assistant":
                import json
                try:
                    data = json.loads(message["content"])
                    if isinstance(data, dict) and data.get("type") == "render":
                        component = data.get("component")
                        props = data.get("props", {})
                        
                        if component == "DiscoveryQuestion":
                            st.info(props.get("question", "Please select an option:"))
                            options = props.get("options", [])
                            cols = st.columns(len(options))
                            for i, option in enumerate(options):
                                 if cols[i].button(option, key=f"btn_{idx}_{i}"):
                                      st.session_state.assistant_prompt = option
                                      st.rerun()
                    
                    elif isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
                        st.dataframe(data)
                except:
                    pass
            
    # Chat input at bottom
    prompt = None
    chat_prompt = st.chat_input("Ask AI Assistant anything...")
    if chat_prompt:
        prompt = chat_prompt

    # Check if a prompt was triggered from other tabs
    if "assistant_prompt" in st.session_state and st.session_state.assistant_prompt:
        prompt = st.session_state.assistant_prompt
        st.session_state.assistant_prompt = None # Clear it

    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        
        # Stream the response
        with st.chat_message("assistant"):
            message_placeholder = st.empty()
            message_placeholder.markdown("Thinking...")
            
            full_response = [""]
            
            async def _run():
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
                         parts=[types.Part.from_text(text=prompt)]
                     )
                     
                     async for event in runner.run_async(
                         user_id=user_id,
                         session_id=session_id,
                         new_message=new_message
                     ):
                          if event.author == "GatewayConcierge" and event.content and event.content.parts:
                              for part in event.content.parts:
                                  if part.text:
                                      full_response[0] += part.text
                                      message_placeholder.markdown(full_response[0] + "▌")
                                      
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop.run_until_complete(_run())
            
            message_placeholder.markdown(full_response[0])
                
        st.session_state.messages.append({"role": "assistant", "content": full_response[0]})
        st.rerun()


