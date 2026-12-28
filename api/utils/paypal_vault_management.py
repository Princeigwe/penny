import asyncio
import logging
import os

from dotenv import load_dotenv
import requests
import uuid
from .symmetric_encryption import encrypt_data, decrypt_data
from fastapi import HTTPException, status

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
    return response.json()["access_token"]
  except Exception as e:
    logging.error(f"Error getting access token: {e}")
    return None


async def generate_paypal_vault_setup_token():
  """
  Generates a vault setup token which will be used to setup a vault payment token for automated payment
  """
  try:
    access_token = await get_access_token()
    if not access_token:
      return None
    
    response = requests.post(
      url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v3/vault/setup-tokens",
      headers={
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "PayPal-Request-Id": str(uuid.uuid4()),
      },
      json={
        "payment_source": {
          "paypal": {
            "usage_type": "MERCHANT",
            "experience_context": {
              "return_url": f"{frontend_url}/autonomy?approved=true", # the redirect-url after a customer approves to generate a vault setup token 
              "cancel_url": f"{frontend_url}/autonomy?cancelled=true", # the redirect-url if a customer denies to generate a vault setup token 
            }
          }
        }
      }
    )

    response.raise_for_status()
    # print("PAYPAL API RESPONSE: ", response.json())
    data = response.json()

    # extracting important data from the API response
    payer_action_data = next(
      (link for link in data["links"] if link["rel"] == "approve"),
      None,
    )
    payer_vault_setup_approval_link = payer_action_data["href"]
    vault_setup_token_id = data["id"]

    return {
      "payer_vault_setup_approval_link": payer_vault_setup_approval_link,
      "vault_setup_token_id": vault_setup_token_id, # this will be used by the frontend to exchange it for a payment token upon successful customer approval
    }
  except HTTPException as e:
    logging.error(f"Error generating vault setup token: {e}")
    raise HTTPException(
      detail="Error generating Paypal vault token",
      status_code=status.HTTP_500_INTERNAL_SERVER_ERROR
    )



async def generate_paypal_vault_payment_token(vault_setup_token_id: str):
  """
  Exchange approved setup token for a vault payment token for automated payments
  """
  try:
    access_token = await get_access_token()
    if not access_token:
      return None
    
    response = requests.post(
      url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v3/vault/payment-tokens",
      headers={
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "PayPal-Request-Id": str(uuid.uuid4()),
      },
      json={
        "payment_source": {
          "token": {
            "id": vault_setup_token_id, 
            "type": "SETUP_TOKEN"
          }
        }
      }
    )

    response.raise_for_status()
    print("PAYPAL API RESPONSE: ", response.json())
    data = response.json()
    vault_payment_token = data["id"]

    # encrypting the vault payment token
    encrypted_vault_payment_token = encrypt_data(vault_payment_token)
    encrypted_vault_payment_token_string = encrypted_vault_payment_token.decode() # converting the encrypted bytes data to string
    computed_response = {
      "encrypted_vault_payment_token_string": encrypted_vault_payment_token_string
    }
    print("COMPUTED RESPONSE: ", computed_response)
    return computed_response
  except Exception as e:
    logging.error(f"Error generating vault payment token: {e}")
    return None


async def delete_paypal_vault_payment_token(vault_payment_token_id: str):
  """
  Delete a vault payment token
  """
  try:
    access_token = await get_access_token()
    if not access_token:
      return None

    decrypted_vault_token = decrypt_data(vault_payment_token_id)
    response = requests.delete(
      # url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v3/vault/payment-tokens/{vault_payment_token_id}",
      url=f"{PAYPAL_SANDBOX_API_BASE_URL}/v3/vault/payment-tokens/{decrypted_vault_token}",
      headers={
        "Authorization": f"Bearer {access_token}",
        "PayPal-Request-Id": str(uuid.uuid4()),
      },
    )

    response.raise_for_status()
    computed_response = {
      "status": "success",
      "message": "Vault payment token deleted successfully",
    }
    print("COMPUTED RESPONSE: ", computed_response)
    return computed_response
  except Exception as e:
    logging.error(f"Error deleting vault payment token: {e}")
    return None



##### TESTING SCRIPT ######``

if __name__ == "__main__":
  # generate_vault_setup_token_response = asyncio.run(generate_paypal_vault_setup_token())
  vault_setup_token = "8J029613N2479672X"
  # paypal_vault_payment_token_response = asyncio.run(generate_paypal_vault_payment_token(vault_setup_token))
  delete_paypal_vault_payment_token_response = asyncio.run(delete_paypal_vault_payment_token(vault_setup_token))
