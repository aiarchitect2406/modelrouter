import asyncio
from gateway_agent.agent import agent
from google.adk.runners import InMemoryRunner
from google.genai import types

async def run_test_case(runner, session_id, user_id, prompt):
    print(f"\n--- Test Case: {prompt} ---")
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
                    print(f"Agent: {part.text}")

async def main():
    async with InMemoryRunner(app_name="GatewayConcierge", agent=agent) as runner:
        session_id = "test_session"
        user_id = "test_user"
        
        try:
            await runner.session_service.create_session(
                app_name="GatewayConcierge",
                user_id=user_id,
                session_id=session_id
            )
        except Exception:
            pass
            
        # Test 1: Onboard
        await run_test_case(runner, session_id, user_id, 
            "Please create a new caller for identity 'test@example.com' and tenant 'test-team'.")
            
        # Test 2: Get
        await run_test_case(runner, session_id, user_id, 
            "Can you show me the configuration for 'test@example.com'?")
            
        # Test 3: Update
        await run_test_case(runner, session_id, user_id, 
            "Please update the rate limit for 'test@example.com' to 50 RPM.")
            
        # Test 4: Delete
        await run_test_case(runner, session_id, user_id, 
            "I need to delete the caller 'test@example.com'.")
            
        # Test 5: Terraform
        await run_test_case(runner, session_id, user_id, 
            "Can you run a terraform plan for the infrastructure?")

if __name__ == "__main__":
    asyncio.run(main())
