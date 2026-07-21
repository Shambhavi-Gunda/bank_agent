"""
Shared LLM client helper — wraps Groq's free, OpenAI-compatible API.

Get a free API key (no credit card required) at https://console.groq.com/keys
and set it as the GROQ_API_KEY environment variable.

Groq deprecates/renames model names periodically (open-weight models only,
served on their fast LPU hardware). If MODEL below stops working, check
https://console.groq.com/docs/models for the current recommended model.
"""
import os

MODEL = "openai/gpt-oss-120b"   # strong free-tier model as of mid-2026
FAST_MODEL = "llama-3.1-8b-instant"  # smaller/faster, higher free rate limits


def get_client():
    """Returns a Groq client, or None if groq isn't installed / no API key set."""
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        return None
    try:
        from groq import Groq
    except ImportError:
        return None
    return Groq(api_key=api_key)
