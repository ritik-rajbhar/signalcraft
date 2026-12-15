"""Entry point: `python main.py` (reads PORT, default 8080)."""
import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("vera.server:app", host="0.0.0.0", port=int(os.getenv("PORT", "8080")), workers=1, log_level="warning")
