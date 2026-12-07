import os

# Tests never send email text to a real model; extractor tests pass a scripted model explicitly.
os.environ["STUDENT_SECRETARY_EXTRACT"] = "rules"
# Tests never call the real chat model either: a test that needs one passes a scripted model.
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("GOOGLE_API_KEY", None)
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("STUDENT_SECRETARY_MODEL", None)  # the default (Gemini) path
os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
# Tests run on the demo day at 08:00 so "today", "this week", and the sample inbox stay deterministic.
os.environ["STUDENT_SECRETARY_TODAY"] = "2026-12-04T08:00"
