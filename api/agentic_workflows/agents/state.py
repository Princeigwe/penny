import base64
import json
import logging
import os
import warnings
from typing import Annotated, Literal, TypedDict

from dotenv import load_dotenv

from langchain_core.messages import AIMessage, AnyMessage
from langchain_core.messages.tool import ToolCall
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.prebuilt import ToolNode
from langgraph.types import Command, interrupt
from psycopg_pool import AsyncConnectionPool

from ..enums.user_intent import User_Intent
from ..llm import llm
from ..memory.context_window import trimmed_messages
from ..outputs.coordinator_output import Coordinator_Classifier_Output
from ..outputs.product_search_request_parser import Product_Search_Request_Parser, Product_Image_Search_Request_Parser
from ..outputs.order_items_parser import OrderItemsParser
from ..templates.user_intent_classifier import (
    template as user_intent_classifier_template,
)
from ..templates.system_intro_template import template as system_intro_template
from ..templates.product_search_request_template import template as product_search_request_template
from ..templates.product_search_response_template import template as product_search_response_template
from ..templates.order_items_aggregator_template import template as order_items_aggregator_template
from ..templates.create_order_template import template as create_order_template
from ..templates.auto_payment_capture_template import template as auto_payment_capture_template
from ..templates.manual_capture_order_template import template as manual_capture_order_template
from ..templates.product_image_search_request_template import template as product_image_search_request_template
from ..templates.product_image_search_response_template import template as product_image_search_response_template

from ..tools.channel3_tools import product_search, image_search
from ..tools.paypal_tools import create_order, vault_payment_token_exists, auto_create_order_and_capture_payment, capture_order
from ..tools.system_order_tools import settle_order

from modules.orders.dtos.order_items_dto import OrderItemsDto
from utils.sse_management import publish_sse

from langfuse import observe


from typing import TYPE_CHECKING

# if TYPE_CHECKING:
  # from modules.vault_tokens.vault_token_service import agent_check_user_payment_token_exists
  # from ..tools.paypal_tools import create_order, vault_payment_token_exists
  # from ..tools.auth_tools import generate_agent_access_token


ENVIRONMENT=os.environ.get("ENVIRONMENT")


POSTGRES_USER = os.environ.get("DB_USERNAME")
POSTGRES_PASSWORD = os.environ.get("DB_PASSWORD")
POSTGRES_DB = os.environ.get("DB_NAME")
POSTGRES_HOST = os.environ.get("DB_HOST")
POSTGRES_PORT = os.environ.get("DB_PORT")

LOCAL_DB = (
    f"postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}/{POSTGRES_DB}"
)

REMOTE_DB= ( os.environ.get("REMOTE_DATABASE_URL") )

DATABASE_URL = REMOTE_DB if ENVIRONMENT == "production" else LOCAL_DB


connection_kwargs = {
  "autocommit": True,
  "prepare_threshold": 0,
}


class State(TypedDict):
  user_id: str
  messages: Annotated[list[AnyMessage], add_messages]
  query: str
  intent: str
  product_description: str | None = None
  min_price: int | None = None
  max_price: int | None = None
  gender: str | None = None
  order_id: str | None = None
  order_items: OrderItemsDto | None = None
  total_price: float | None = None
  currency: str | None = None
  paypal_vault_payment_token_exists: bool = False
  auto_payment_capture_status: str | None = None
  image_content: str | None = None


class ConfigSchema(TypedDict):
  msg: str


state_workflow = StateGraph(State, config_schema=ConfigSchema)


@observe(as_type='agent')
def coordinator_agent(state: State, config=ConfigSchema):
  """
  The coordinator agent is the main orchestrator of the state workflow.

  It is responsible for: assigning messages to agents based on the user's intent

  Args:
    state (State): The current state of the workflow.
    config (ConfigSchema): The configuration of the workflow.
  """
  msg = config["configurable"].get("msg")
  if not msg:
      return
  parser = JsonOutputParser(pydantic_object=Coordinator_Classifier_Output)
  prompt = PromptTemplate(
    template=user_intent_classifier_template,
    partial_variables={"format_instructions": parser.get_format_instructions},
  )
  formatted_prompt = prompt.format(query=msg)
  llm_response = llm.invoke(formatted_prompt)
  json_parsed_response = parser.parse(llm_response.content)

  return {"query": msg, "intent": json_parsed_response["intent"]}


@observe(as_type='agent')
def system_enquiry_agent(state: State):
  """
  This agent is responsible for answering questions based on system functionalities
  """
  prompt = PromptTemplate.from_template(system_intro_template)
  formatted = prompt.format(
    query=state["query"], state_messages=state.get("messages", [])
  )
  llm_response = llm.invoke(formatted)
  return {"messages": [llm_response]}


@observe(as_type='agent')
def search_product_request_agent(state: State):
  """
  this agent is responsible for searching products on the web based on user queries, along with filters.
  """
  last_human_message = state["messages"][-1].content
  parser = JsonOutputParser(pydantic_object=Product_Search_Request_Parser)
  prompt = PromptTemplate(
    template=product_search_request_template,
    partial_variables={"format_instructions": parser.get_format_instructions},
  )
  formatted_prompt = prompt.format(query=last_human_message)
  llm_response = llm.invoke(formatted_prompt)
  json_parsed_response = parser.parse(llm_response.content)
  # logging.info(
  #   f"Agentic Workflow: State Graph: computed search product request agent response {json_parsed_response}"
  # )
  return {
    "product_description": json_parsed_response["product_description"],
    "min_price": json_parsed_response["min_price"],
    "max_price": json_parsed_response["max_price"],
    "gender": json_parsed_response["gender"],
  }


product_search_tool_node = ToolNode(tools=[product_search])
@observe(as_type='agent')
async def search_product_response_agent(state: State):
  """
  this agent is responsible for giving a response based on the query initiated by the search_product_request_agent
  """
  dummy_ai_message = AIMessage(
    content="",
    tool_calls = [
      ToolCall(
        name="product_search",
        args={
          "query": state["product_description"],
          "min_price": state["min_price"],
          "max_price": state["max_price"],
          "gender": state["gender"],
        },
        id="call_2"
      )
    ]
  )
  product_search_results = await product_search_tool_node.ainvoke([dummy_ai_message])

  product_search_response_prompt = PromptTemplate.from_template(
    template=product_search_response_template
  )
  formatted_prompt = product_search_response_prompt.format(
    query=state["query"],
    product_search_results=product_search_results
  )
  llm_response = llm.invoke(formatted_prompt)
  # logging.info(
  #   f"Agentic Workflow: State Graph: computed search product response agent response {llm_response.content}"
  # )
  return {"messages": [llm_response]}


@observe(as_type='agent')
def search_product_with_image_request_agent(state: State):
  """
  this agent is responsible for capturing image product content to be searched on Channel3.
  """
  last_human_message = state["messages"][-1].content
  image_content = state["image_content"]
  parser = JsonOutputParser(pydantic_object=Product_Image_Search_Request_Parser)
  prompt = PromptTemplate(
    template=product_image_search_request_template,
    partial_variables={"format_instructions": parser.get_format_instructions}
  )
  formatted_prompt = prompt.format(
    image_content=image_content,
    query=last_human_message
  )
  llm_response = llm.invoke(formatted_prompt)
  json_parsed_response = parser.parse(llm_response.content)

  # logging.info(
  #   f"Agentic Workflow: State Graph: computed search product image request agent response {json_parsed_response}"
  # )

  return {
    "image_content": image_content,
    "min_price": json_parsed_response["min_price"],
    "max_price": json_parsed_response["max_price"],
    "gender": json_parsed_response["gender"],
  }


image_search_tool_node = ToolNode(tools=[image_search])
@observe(as_type='agent')
async def search_product_with_image_response_agent(state: State):
  """
  this agent is responsible for responding with the result of product image search
  """

  # base64 encoding of langgraph state[image_content] string
  image_b64 = base64.b64encode(state["image_content"]).decode("utf-8")

  dummy_ai_message = AIMessage(
    content="",
    tool_calls=[
      ToolCall(
        name="image_search",
        args={
          # "image_content": state["image_content"],
          "image_content": image_b64,
          "min_price": state["min_price"],
          "max_price": state["max_price"],
          "gender": state["gender"],
        },
        id="call_10"
      )
    ]
  )

  product_image_search_results = await image_search_tool_node.ainvoke([dummy_ai_message])

  image_search_response_prompt = PromptTemplate.from_template(
    template=product_image_search_response_template
  )
  formatted_prompt = image_search_response_prompt.format(
    product_image_search_results=product_image_search_results
  )
  llm_response = llm.invoke(formatted_prompt)
  # logging.info(
  #     f"Agentic Workflow: State Graph: computed search product image response agent response {llm_response.content}"
  #   )
  # cleaning image content state after operation
  image_content = None
  return {
    "image_content": image_content,
    "messages": [llm_response]
  }



@observe(as_type='agent')
def order_items_aggregate_agent(state: State):
  """
  this agent is responsible for aggregating order items from the user's messages.
  """
  trimmed_state_messages = trimmed_messages(state["messages"])
  user_id = state["user_id"]
  parser = JsonOutputParser(pydantic_object=OrderItemsParser)
  prompt = PromptTemplate(
    template=order_items_aggregator_template,
    partial_variables={"format_instructions": parser.get_format_instructions},
  )
  formatted_prompt = prompt.format(query=state["query"], state_messages=trimmed_state_messages)
  llm_response = llm.invoke(formatted_prompt)
  json_parsed_response = parser.parse(llm_response.content)
  # logging.info(
  #   f"Agentic Workflow: State Graph: computed order items aggregate agent response {json_parsed_response}"
  # )
  return {
    "order_items": json_parsed_response["order_items"],
    "total_price": json_parsed_response["total_price"],
    "currency": json_parsed_response["currency"]
  }


# access_token_generator_tool_node = ToolNode(tools=[generate_agent_access_token])
vault_payment_token_checker_tool_node = ToolNode(tools=[vault_payment_token_exists])
@observe(as_type='agent')
async def auto_payment_decision_agent(state: State):
  """
  This agent is responsible for deciding whether to proceed with auto-payment or not.
  """
  user_id = state["user_id"]
  print("state user_id", str(user_id))
  dummy_ai_message = AIMessage(
    content="",
    tool_calls = [
      ToolCall(
        name="vault_payment_token_exists",
        args={
          "user_id":str(user_id)
        },
        id="call_4"
      )
    ]
  )

  # agent_access_token_result = await access_token_generator_tool_node.ainvoke([dummy_ai_message])
  # tool_message = agent_access_token_result[0]
  # agent_access_token = tool_message.content

  vault_payment_token_exists_result = await vault_payment_token_checker_tool_node.ainvoke([dummy_ai_message])
  tool_message = vault_payment_token_exists_result[0]
  payment_token_exists = tool_message.content

  # logging.info(f"Agentic Workflow: State Graph: computed auto payment decision agent response :{payment_token_exists}")
  return {"paypal_vault_payment_token_exists": payment_token_exists}



paypal_create_order_tool_node = ToolNode(tools=[create_order])
@observe(as_type='agent')
async def order_create_agent(state: State):
  """
  this agent is responsible for generating link that creates a PayPal order.
  """
  order_items = state["order_items"]
  total_price = state["total_price"]
  dummy_ai_message = AIMessage(
    content="",
    tool_calls=[
      ToolCall(
        name="create_order",
        args={
          "amount": total_price,
        },
        id="call_1"
      )
    ]
  )
  paypal_create_order_result = await paypal_create_order_tool_node.ainvoke([dummy_ai_message])
  tool_message = paypal_create_order_result[0]
  payload = json.loads(tool_message.content)

  paypal_payment_link = payload["payer_action_browser_link"]
  order_id = payload["order_id"]
  # logging.info(
  #   f"Agentic Workflow: State Graph: computed paypal create order result {paypal_create_order_result}"
  # )

  paypal_create_order_prompt = PromptTemplate.from_template(
    template=create_order_template
  )
  formatted_prompt = paypal_create_order_prompt.format(
    order_items=order_items,
    total_price=total_price,
    paypal_payment_link=paypal_payment_link
  )
  llm_response = llm.invoke(formatted_prompt)
  # logging.info(
  #   f"Agentic Workflow: State Graph: computed order create agent response {llm_response.content}"
  # )

  # passing user and order IDs to the sse_generator for frontend to stream data with server-sent-events
  user_id = state["user_id"]
  await publish_sse(
    {
      "user_id": str(user_id),
      "order_id": str(order_id)
    }
  )

  return {"messages": [llm_response], "order_id": order_id}


auto_order_and_payment_tool_node = ToolNode(tools=[auto_create_order_and_capture_payment])
settle_order_tool_node = ToolNode(tools=[settle_order])
@observe(as_type='agent')
async def auto_capture_paypal_order_agent(state: State):
  """
  This agent is responsible for full autonomy of auto-capturing payments for paypal orders.
  It is only operational with the user's Paypal payment token obtained after approval
  """
  user_id = state["user_id"]
  dummy_ai_message = AIMessage(
    content="",
    tool_calls = [
      ToolCall(
        name="auto_create_order_and_capture_payment",
        args={
          "user_id":str(user_id),
          "amount": state["total_price"]
        },
        id="call_5"
      )
    ]
  )

  dummy_ai_message_settle_order = AIMessage(
    content="",
    tool_calls = [
      ToolCall(
        name="settle_order",
        args={
          "user_id":str(user_id),
          "paid_amount": state["total_price"],
          "paypal_order_id": state["order_id"],
          "order_items": state["order_items"],
          "is_autonomous": True
        },
        id="call_6"
      )
    ]
  )


  auto_payment_tool_result = await auto_order_and_payment_tool_node.ainvoke([dummy_ai_message])
  auto_payment_tool_message = auto_payment_tool_result[0]
  print("tool_message", auto_payment_tool_message)
  payload_response = json.loads(auto_payment_tool_message.content)
  status = payload_response["status"]
  # logging.info(
  #   f"Agentic Workflow: State Graph: computed auto capture paypal order agent response {status}"
  # )

  # settle order on the system's database
  settle_order_tool_result = await settle_order_tool_node.ainvoke([dummy_ai_message_settle_order])
  settle_order_tool_message = settle_order_tool_result[0]
  print("settle_order_tool_message", settle_order_tool_message)

  auto_payment_capture_prompt = PromptTemplate.from_template(
    template=auto_payment_capture_template
  )
  formatted_prompt = auto_payment_capture_prompt.format(
    capture_result=payload_response,
    order_items=state["order_items"],
    total_price=state["total_price"],
    currency=state["currency"]
  )

  llm_response = llm.invoke(formatted_prompt)

  return{
    "auto_payment_capture_status": status,
    "messages": [llm_response]
  }


capture_order_tool_node = ToolNode(tools=[capture_order])
@observe(as_type='agent')
async def manual_capture_order_agent(state: State):
  """
  This agent is responsible for manually capturing payments and settling created orders on the system's database.
  """
  user_id = state["user_id"]
  order_id = state["order_id"]
  dummy_ai_message_capture_order = AIMessage(
    content="",
    tool_calls = [
      ToolCall(
        name="capture_order",
        args={
          "order_id":str(order_id),
        },
        id="call_8"
      )
    ]
  )

  dummy_ai_message_settle_order = AIMessage(
    content="",
    tool_calls = [
      ToolCall(
        name="settle_order",
        args={
          "user_id":str(user_id),
          "paid_amount": state["total_price"],
          "paypal_order_id": state["order_id"],
          "order_items": state["order_items"],
          "is_autonomous": False
        },
        id="call_9"
      )
    ]
  )
  capture_order_tool_result = await capture_order_tool_node.ainvoke([dummy_ai_message_capture_order])
  capture_order_tool_message = capture_order_tool_result[0]

  print("capture_order_tool_message", capture_order_tool_message)
  payload_response = json.loads(capture_order_tool_message.content)

  # logging.info(
  #     f"Agentic Workflow: State Graph: computed auto manual capture order agent response {payload_response}"
  # )

  if payload_response["status"] == "COMPLETED":
    # settle order on the system's database
    settle_order_tool_result = await settle_order_tool_node.ainvoke([dummy_ai_message_settle_order])
    settle_order_tool_message = settle_order_tool_result[0]
    print("settle_order_tool_message", settle_order_tool_message)


  manual_capture_order_prompt = PromptTemplate.from_template(
    template=manual_capture_order_template,
  )
  last_human_message=state["messages"][-1].content
  formatted_prompt = manual_capture_order_prompt.format(
    capture_order_response=payload_response,
    query=last_human_message,
    order_items=state["order_items"],
    total_price=state["total_price"],
    currency=state["currency"]
  )

  llm_response = llm.invoke(formatted_prompt)
  return{
    "messages": [llm_response]
  }




state_workflow.add_node("coordinator_agent", coordinator_agent)
state_workflow.add_node("system_enquiry_agent", system_enquiry_agent)
state_workflow.add_node("search_product_request_agent", search_product_request_agent)
state_workflow.add_node("search_product_response_agent", search_product_response_agent)
state_workflow.add_node(
  "search_product_with_image_request_agent", search_product_with_image_request_agent
)
state_workflow.add_node(
  "order_items_aggregate_agent", order_items_aggregate_agent
)
state_workflow.add_node(
  "auto_payment_decision_agent", auto_payment_decision_agent
)
state_workflow.add_node(
  "order_create_agent", order_create_agent
)
state_workflow.add_node("auto_capture_paypal_order_agent", auto_capture_paypal_order_agent)
state_workflow.add_node("manual_capture_order_agent", manual_capture_order_agent)
state_workflow.add_node("search_product_with_image_response_agent", search_product_with_image_response_agent)

@observe(as_type='agent')
def coordinator_agent_condition(state: State):
  coordinating_intent = state["intent"]
  print("coordinator state intent", coordinating_intent)
  image_content = state["image_content"]
  # print("coordinator state image:", image_content)
  if image_content is not None:
    return "search_product_with_image_request_agent"
  elif coordinating_intent == User_Intent.SYSTEM_ENQUIRY:
    return "system_enquiry_agent"
  elif coordinating_intent == User_Intent.PRODUCT_SEARCH:
    return "search_product_request_agent"
  elif coordinating_intent == User_Intent.ORDER_PAYMENT_CAPTURE:
    return "manual_capture_order_agent"
  else:
    return "order_items_aggregate_agent"


def autonomous_payment_condition(state: State):
  raw = state.get("paypal_vault_payment_token_exists", False)
  if isinstance(raw, str):
    token_exists = raw.strip().lower() == "true"
  else:
    token_exists = bool(raw)

  logging.info(f"Agentic Workflow: State Graph: vault token exists = {token_exists!r} (raw={raw!r}), order_id={state.get('order_id')!r}")

  if token_exists and state.get("order_id"):
    return "auto_capture_paypal_order_agent"   # Buy for me
  return END   


#TODO: uncomment this if debug test does not work
# def autonomous_payment_condition(state: State):
#   # converting state["paypal_vault_payment_token_exists"] to boolean in case it is a string
#   raw = state.get("paypal_vault_payment_token_exists", False)
#   if isinstance(raw, str):
#     token_exists = raw.strip().lower() == "true"
#   else:
#     token_exists = bool(raw)
# 
#   # logging.info(f"Agentic Workflow: State Graph: vault token exists = {token_exists!r} (raw={raw!r})")
# 
#   if token_exists:
#     return "auto_capture_paypal_order_agent"
#   return "order_create_agent"



state_workflow.add_edge(START, "coordinator_agent")
state_workflow.add_conditional_edges("coordinator_agent", coordinator_agent_condition)
state_workflow.add_edge("system_enquiry_agent", END)
state_workflow.add_edge("search_product_request_agent", "search_product_response_agent")
state_workflow.add_edge("search_product_response_agent", END)
state_workflow.add_edge("search_product_with_image_request_agent", "search_product_with_image_response_agent")
state_workflow.add_edge("search_product_with_image_response_agent", END)


state_workflow.add_edge("auto_payment_decision_agent", "order_create_agent")   # always create the order first
state_workflow.add_conditional_edges("order_create_agent", autonomous_payment_condition)
state_workflow.add_edge("auto_capture_paypal_order_agent", END)

#TODO: uncomment this if debug test does not work
# state_workflow.add_edge("order_items_aggregate_agent", "auto_payment_decision_agent")
# state_workflow.add_conditional_edges("auto_payment_decision_agent", autonomous_payment_condition)
# state_workflow.add_edge("auto_capture_paypal_order_agent", END)
# state_workflow.add_edge("order_create_agent", END)
# state_workflow.add_edge("manual_capture_order_agent", END)



async def state_run(human_msg: str, user_thread_id: str, image_content: str = None):
  try:
    # ignoring runtime warnings
    warnings.filterwarnings("ignore")
    connection_pool = AsyncConnectionPool(
      conninfo=DATABASE_URL,
      max_size=30,
      kwargs=connection_kwargs,
      open=False,  # open explicitly below (avoids the deprecation warning)
    )
    await connection_pool.open()
    checkpointer = AsyncPostgresSaver(connection_pool)
    await checkpointer.setup()

    graph = state_workflow.compile(checkpointer=checkpointer)
    user_configuration = {
      "configurable": {"thread_id": user_thread_id, "msg": human_msg},
    }

    # getting the current state of the graph and checking if it has been interrupted
    current_state = await graph.aget_state(user_configuration)

    # logging.info(
    #   f"Agentic Workflow: State Graph: current interrupt graph state {current_state}"
    # )

    # if the graph has been interrupted, it means we are waiting for human feedback.. resume with human feedback
    if current_state and current_state.next:
      # if so, resume with the user's feedback
      state_messages = await graph.ainvoke(
        Command(resume=human_msg), user_configuration
      )
    else:
      # logging.info(
      #   "Agentic Workflow: State Graph: current un-interrupt graph state"
      # )

      # otherwise, start a new turn
      state_messages = await graph.ainvoke(
        {"messages": [human_msg], "user_id": user_thread_id, "image_content": image_content}, 
        user_configuration
      )

    return state_messages
  finally:
    await connection_pool.close()
