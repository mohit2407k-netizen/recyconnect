import os
import json
import mimetypes
import time
import traceback
from fastapi import FastAPI, UploadFile, File, HTTPException
from google import genai
from google.genai import types
from payment_test import router as payment_router
from storage_api import router as storage_router

app = FastAPI(title="RecyConnect AI")
app.include_router(payment_router)
app.include_router(storage_router)

API_KEY = os.environ.get("GEMINI_API_KEY")
if not API_KEY:
    raise RuntimeError("GEMINI_API_KEY is not set.")
client = genai.Client(api_key=API_KEY)

@app.get("/")
def home():
    return {"status": "online", "service": "RecyConnect AI"}

@app.post("/analyze-ewaste")
async def analyze_ewaste(file: UploadFile = File(...)):
    content_type = file.content_type
    if not content_type or not content_type.startswith("image/"):
        guessed_type, _ = mimetypes.guess_type(file.filename or "")
        if guessed_type and guessed_type.startswith("image/"):
            content_type = guessed_type
        else:
            raise HTTPException(status_code=400, detail="Please upload a valid image.")
    image_bytes = await file.read()
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Image is empty.")
    prompt = """
You are an e-waste classification assistant for RecyConnect.
Analyze the uploaded e-waste image.
Choose ONLY ONE material from:
- PCB / Electronic Parts
- Mobile Phones
- Computers / Laptops
- Batteries
- Cables / Wires
- Other E-Waste
Return ONLY valid JSON in this exact structure:
{
  "material": "...",
  "confidence": 0.0,
  "condition": "...",
  "safety": "...",
  "observation": "..."
}
Rules:
- confidence must be between 0 and 1.
- Do not invent details that cannot reasonably be seen.
- If the image is unclear, use "Other E-Waste" and a lower confidence.
- For batteries or visibly damaged components, mention an appropriate safety warning.
- Keep observation short.
"""
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            print(f"Gemini attempt {attempt}/{max_attempts}")
            response = client.models.generate_content(
                model="gemini-3.1-flash-lite",
                contents=[types.Part.from_bytes(data=image_bytes, mime_type=content_type), prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    thinking_config=types.ThinkingConfig(thinking_level="minimal"),
                ),
            )
            if not response.text:
                raise Exception("Gemini returned an empty response.")
            return json.loads(response.text)
        except Exception as e:
            error_text = str(e)
            if any(code in error_text for code in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "500")) and attempt < max_attempts:
                time.sleep(attempt * 2)
                continue
            traceback.print_exc()
            raise HTTPException(status_code=500, detail="AI analysis failed.")
    raise HTTPException(status_code=500, detail="AI analysis failed after multiple attempts.")
