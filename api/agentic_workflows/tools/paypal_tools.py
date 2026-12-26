import asyncio
import logging
import os

from dotenv import load_dotenv
from langchain_core.tools import tool
import requests
import uuid

from fastapi import Depends
from database_config import SessionLocal
from typing import TYPE_CHECKING
from .auth_tools import generate_agent_access_token
from modules.vault_tokens.vault_token_service import agent_check_user_payment_token_exists, agent_get_user_payment_token

from langfuse import observe


# if TYPE_CHECKING:

load_dotenv(override=True)

PAYPAL_SANDBOX_CLIENT_ID=os.environ.get("PAYPAL_BUSINESS_SANDBOX_CLIENT_ID")
PAYPAL_SANDBOX_SECRET=os.environ.get("PAYPAL_BUSINESS_SANDBOX_SECRET_KEY")
PAYPAL_SANDBOX_API_BASE_URL="https://api-m.sandbox.paypal.com"


frontend_url = os.environ.get('FRONTEND_URL')


async def get_access_token():
  try:
    response = requests.post(
      url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v1/oauth2/token",
      auth=(PAYPAL_SANDBOX_CLIENT_ID, PAYPAL_SANDBOX_SECRET),
      data={"grant_type": "client_credentials"}
    )
    response.raise_for_status()
    print("PAYPAL API RESPONSE: ", response.json())
    return response.json()["access_token"]
  except Exception as e:
    logging.error(f"Error getting access token: {e}")
    return None


@tool(description="create order with PayPal Orders API")
@observe(as_type='tool')
async def create_order(amount: float):
  try:
    access_token = await get_access_token()
    if not access_token:
      return None
    
    response = requests.post(
      url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v2/checkout/orders",
      headers={
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "PayPal-Request-Id": str(uuid.uuid4()),  # idempotency key
      },
      json={
        "intent": "CAPTURE",
        "purchase_units": [
          {
            "reference_id": f"order_{str(uuid.uuid4())}",  # uniquely identifies this purchase unit
            "amount": {
              "currency_code": "USD",
              "value": str(amount)
            }
          }
        ],
        # setting up successful and cancel urls based on customer clicks
        "payment_source": {
          "paypal": {
            "experience_context": {
              "return_url": f"{frontend_url}/order/success", # customer will be redirected to this link upon successful payment 
              "cancel_url": f"{frontend_url}/checkout/cancel", # customer will be redirected to this link upon cancellation of payment 
            }
          }
        },
      }
    )
    response.raise_for_status()
    print("PAYPAL API RESPONSE: ", response.json())
    data = response.json()

    # extracting important data from the API response
    payer_action_data = next(
      (link for link in data["links"] if link["rel"] == "payer-action"),
      None,
    )
    payer_action_browser_link = payer_action_data["href"]
    token = payer_action_browser_link.split("=")[1]
    order_id = data["id"]
    
    extracted_data = {
      "order_id": order_id,
      "token": token,
      "payer_action_browser_link": payer_action_browser_link,
    }
    print("EXTRACTED PAYPAL DATA: ", extracted_data)
    return extracted_data
  except Exception as e:
    logging.error(f"Error creating order: {e}")
    return None


@tool(description="capture order with PayPal Orders API")
@observe(as_type='tool')
async def capture_order(order_id: str):
  access_token = await get_access_token()
  if not access_token:
    return None
    
  response = requests.post(
    url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v2/checkout/orders/{order_id}/capture",
    headers={
      "Authorization": f"Bearer {access_token}",
      "Content-Type": "application/json",
    },
  )
  # response.raise_for_status()
  if not response.ok:
    print("PAYPAL ERROR:", response.status_code, response.text)
    # raise Exception(f"Failed to capture order: {response.status_code} - {response.text}")
    return{
      "status": "error",
      "message": f"Failed to capture order: {response.status_code} - {response.text}"
    }
  print("PAYPAL CAPTURE PAYMENT API RESPONSE: ", response.json())
  return response.json()



@tool(description="Paypal vault payment token checker")
@observe(as_type='tool')
async def vault_payment_token_exists(user_id: str):
  access_token = await generate_agent_access_token()
  with SessionLocal() as db:
    result =  await agent_check_user_payment_token_exists(user_id, access_token, db)
    return result



# @tool(description="Get vault payment token")
async def get_vault_payment_token(user_id: str):
  system_access_token = await generate_agent_access_token()
  with SessionLocal() as db:
    result = await agent_get_user_payment_token(user_id, system_access_token, db)
    print("result", result)
    return result


@tool(description="Auto-capture payment on auto-created order")
@observe(as_type='tool')
async def auto_create_order_and_capture_payment(user_id: str, amount: float):
  """This function creates an order and captures payment in one go, using the PayPal API"""
  vault_payment_token = await get_vault_payment_token(user_id)
  paypal_access_token = await get_access_token()

  response = requests.post(
    url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v2/checkout/orders",
    headers={
      "Authorization": f"Bearer {paypal_access_token}",
      "Content-Type": "application/json",
      "PayPal-Request-Id": str(uuid.uuid4()),  # idempotency key
    },
    json={
      "intent": "CAPTURE",
      "purchase_units": [{"amount": {"currency_code": "USD", "value": amount}}],
      "payment_source": {"paypal": {"vault_id": vault_payment_token}},
    }
  )
  response.raise_for_status()
  print("PAYPAL ORDER API RESPONSE: ", response.json())
  create_order_data = response.json()
  return create_order_data
