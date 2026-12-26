import logging
from dotenv import load_dotenv
from modules.messages.chat_message_service import save_message
from database_config import SessionLocal


from .agents.state import state_run
from langfuse import observe, get_client

load_dotenv(override=True)

langfuse = get_client()
langfuse.auth_check()


class AI_Layer:
  @observe(as_type='agent')
  async def invoke(
    self, 
    human_msg: str, 
    user_thread_id: str, 
    image_content: str = None
  ):
    state = await state_run(human_msg, user_thread_id, image_content)

    # check if there is an interrupt message in the state.
    # if there is, return it to the user for feedback
    if "__interrupt__" in state["messages"]:
      logging.info(
        f"LLM Workflow: HITL interrupt: {state['messages']['__interrupt__']}"
      )
      # the interrupt contains the message to be sent to the user
      interrupt_message = state["messages"]["__interrupt__"][0].value
      return interrupt_message
    else:
      # it's a final response.
      last_ai_message_content = state["messages"][-1].content

      # save the last ai message to the database for ui
      with SessionLocal() as db:
        await save_message(user_id=user_thread_id, sender="Penny", message=last_ai_message_content, db=db)
      return last_ai_message_content


ai = AI_Layer()
