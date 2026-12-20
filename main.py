
from fastapi import FastAPI

app = FastAPI(
    title="Schizer Automation Services",
    description="MailMate automation platform"
)

@app.get("/")
def home():
    return {
        "service": "Schizer Automation Services",
        "product": "MailMate",
        "status": "online"
    }

@app.get("/health")
def health():
    return {"status": "online"}
