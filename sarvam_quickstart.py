import os
from dotenv import load_dotenv
from sarvamai import SarvamAI

load_dotenv()

api_key = os.environ.get("SARVAM_API_KEY")
if not api_key:
    raise RuntimeError("SARVAM_API_KEY is missing from environment or .env")

client = SarvamAI(api_subscription_key=api_key)

response = client.chat.completions(
    model="sarvam-105b",
    messages=[
        {"role": "system", "content": "You are a helpful personal AI assistant."},
        {"role": "user", "content": "Namaste! Kal Rahul ko 5 baje call karna hai — ek short confirmation reply do."},
    ],
)

print(response.choices[0].message.content)
