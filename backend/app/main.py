from fastapi import FastAPI

app = FastAPI(title="Voice Sales Agent V2")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "healthy"}
