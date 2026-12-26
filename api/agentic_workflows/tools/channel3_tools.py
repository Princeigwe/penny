import asyncio
import base64
import os
from typing import Optional

from channel3_sdk import AsyncChannel3
from dotenv import load_dotenv
from langchain_core.tools import tool
from langfuse import observe


load_dotenv(override=True)

client = AsyncChannel3(
    api_key=os.environ.get("CHANNEL3_API_KEY")
)

@tool(description="product search tool with Channel3")
@observe(as_type='tool')
async def product_search(
	query: str, 
	min_price: Optional[int] = None, 
	max_price: Optional[int] = None,
	gender: Optional[str] = None,
):

  search_filters = {}
  price = {}

  if min_price:
    price["min_price"] = min_price
  
  if max_price:
    price["max_price"] = max_price
  
  if price:
    search_filters["price"] = price

  if gender:
    search_filters["gender"] = gender
  
  # if search filters were provided, do a channel3 search with those filters
  if search_filters:
    response = await client.products.search(
      query=query,
      filters=search_filters
    )
  else:
    response = await client.products.search(query=query)

  products = []
  for item in response.items:
    offers = [
      {
        "retailer": o.domain,
        "price": o.price.price,
        "compare_at": o.price.compare_at_price,
        "currency": o.price.currency,
        "availability": o.availability,
        "buy_url": o.url,
      }
      for o in item.offers
    ]
    products.append({
      "id": item.id,
      "title": item.title,
      "brand": item.brands[0].name if item.brands else None,
      "rating": item.ratings.value if item.ratings else None,
      "rating_count": item.ratings.count if item.ratings else None,
      "main_image": next((i.cleaned_url or i.url for i in item.images if i.is_main_image), None),
      "offers": offers,
    })
	
  first_five_products = {"products": products[:5]}
  print(first_five_products)
  return first_five_products


@tool(description="product image search tool with Channel3")
@observe(as_type='tool')
async def image_search(
  image_content: str,
  min_price: Optional[int] = None, 
  max_price: Optional[int] = None,
  gender: Optional[str] = None,
):

  print("State image content: ", image_content)

  image_base_64 = image_content # image content from langgraph state is already base64 encoded

  # filters don't really work with the image search
  search_filters = {}
  price = {}
  
  if min_price:
    price["min_price"] = min_price
    
  if max_price:
    price["max_price"] = max_price
    
  if price:
    search_filters["price"] = price
  
  if gender:
    search_filters["gender"] = gender

  # results = await client.products.search(base64image=image_base_64)
  if search_filters:
    results = await client.products.search(
      base64image=image_base_64,
      filters=search_filters
    )
  else:
    results = await client.products.search(base64image=image_base_64)
  

  print("RESULTS:", results)
  cleaned_results = [
    {"title": item.title, "description": item.description, "offers": item.offers}
    for item in results.items
  ]
  return cleaned_results





async def image_search_test(
  image_content: str,
  min_price: Optional[int] = None, 
  max_price: Optional[int] = None,
  gender: Optional[str] = None,
):
  image_base_64 = base64.b64encode(image_content).decode("utf-8")

  # filters don't really work with the image search
  # search_filters = {
  #   "price": {
  #     "min_price": min_price,
  #     "max_price": max_price,
  #   },
  #   "gender": gender
  # }

  # filters don't really work with the image search
  search_filters = {}
  price = {}
  
  if min_price:
    price["min_price"] = min_price
    
  if max_price:
    price["max_price"] = max_price
    
  if price:
    search_filters["price"] = price
  
  if gender:
    search_filters["gender"] = gender

  # results = await client.products.search(base64image=image_base_64)
  if search_filters:
    results = await client.products.search(
      base64image=image_base_64,
      filters=search_filters
    )
  else:
    results = await client.products.search(base64image=image_base_64)
  

  print("RESULTS:", results)
  cleaned_results = [
    {"title": item.title, "description": item.description, "offers": item.offers}
    for item in results.items
]
  return cleaned_results



###### TESTING SCRIPT ######``

# if __name__ == "__main__":
#   asyncio.run(
# 		product_search(
# 			query="running shoes",
# 			min_price=100,
# 			max_price=300,
# 			gender="female"
# 		)
# 	)
