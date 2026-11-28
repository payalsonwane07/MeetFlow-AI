
import os
import requests
from dotenv import load_dotenv

# Load environment variables from .env
load_dotenv()

# Get Groq API key
api_key = os.getenv("GROQ_API_KEY")

# Check API key
if not api_key:
    print("ERROR: GROQ_API_KEY not found!")
    print("Please check your .env file.")
    raise SystemExit(1)

# Groq models API endpoint
url = "https://api.groq.com/openai/v1/models"

headers = {
    "Authorization": f"Bearer {api_key}",
    "Content-Type": "application/json"
}

print("Connecting to Groq API...")

try:
    response = requests.get(
        url,
        headers=headers,
        timeout=20
    )

    if response.status_code == 200:
        data = response.json()
        models = data.get("data", [])

        print("\nConnection successful!")
        print("Total models found:", len(models))
        print("\nAvailable model IDs:\n")

        for model in models:
            print(model.get("id"))

    elif response.status_code == 401:
        print("ERROR: Invalid API key. Check your .env file.")

    elif response.status_code == 403:
        print("ERROR: Access forbidden. Check account permissions.")

    else:
        print("API Error:", response.status_code)
        print(response.text)

except requests.exceptions.Timeout:
    print("ERROR: Request timed out.")

except requests.exceptions.ConnectionError:
    print("ERROR: Internet connection problem.")

except requests.exceptions.RequestException as error:
    print("ERROR:", error)
