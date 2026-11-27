from fastapi import FastAPI

app = FastAPI(title="Meteo Generator")


@app.get("/")
def home():
    return {"status": "Serveris veikia"}


@app.get("/health")
def health():
    return {"status": "ok"}
