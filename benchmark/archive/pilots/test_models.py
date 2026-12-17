import os
import time
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

client = OpenAI(
    base_url="https://openrouter.ai/api/v1",
    api_key=os.environ["OPENROUTER_API_KEY"],
    timeout=180,
    max_retries=0
)

models = [
    "openai/gpt-6.2-sol",
    "anthropic/claude-sonnet-5.5",
    "google/gemini-4-hydrogen",
    "deepseek/deepseek-r1-0528"
]

for model in models:
    print("\nTesting:", model, flush=True)

    start = time.time()

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": "What is 5 + 5? Answer briefly."
                }
            ],
            max_tokens=2048
        )

        content = response.choices[0].message.content

        if not content:
            raise RuntimeError("Empty model response")

        print("Response:", content)
        print("Returned model:", response.model)
        print("Finish reason:", response.choices[0].finish_reason)
        print("Input tokens:", response.usage.prompt_tokens)
        print("Output tokens:", response.usage.completion_tokens)
        print("Time:", round(time.time() - start, 2), "seconds")
        print("STATUS: SUCCESS")

    except Exception as e:
        print("STATUS: FAILED")
        print("Error:", e)

