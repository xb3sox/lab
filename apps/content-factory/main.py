import os, time, json
import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import httpx

DSN = os.environ["DATABASE_URL"]
LLM = os.environ["LITELLM_URL"]
KEY = os.environ["LITELLM_KEY"]
app = FastAPI(title="content-factory", version="0.1.0")


def db():
    return psycopg.connect(DSN, connect_timeout=5)


@app.on_event("startup")
def init_db():
    for attempt in range(20):
        try:
            with db() as c, c.cursor() as cur:
                cur.execute("""create table if not exists brand (
                    id serial primary key,
                    name text unique not null,
                    tone text not null default '',
                    created_at timestamptz default now())""")
                cur.execute("""create table if not exists draft (
                    id serial primary key,
                    brand_id int references brand(id) on delete cascade,
                    prompt text not null,
                    body text not null,
                    model text,
                    created_at timestamptz default now())""")
                c.commit()
            return
        except Exception:
            time.sleep(2)
    raise RuntimeError("database unavailable")


class BrandIn(BaseModel):
    name: str
    tone: str = ""


class GenIn(BaseModel):
    brand: str
    brief: str
    model: str = "local-fast"


@app.get("/health")
def health():
    try:
        with db() as c, c.cursor() as cur:
            cur.execute("select 1")
        return {"ok": True}
    except Exception as e:
        raise HTTPException(503, f"db: {e}")


@app.post("/brands")
def add_brand(b: BrandIn):
    with db() as c, c.cursor() as cur:
        cur.execute(
            "insert into brand(name,tone) values(%s,%s) on conflict (name) do update set tone=excluded.tone returning id",
            (b.name, b.tone))
        bid = cur.fetchone()[0]
        c.commit()
    return {"id": bid, "name": b.name}


@app.get("/brands")
def list_brands():
    with db() as c, c.cursor() as cur:
        cur.execute("select id,name,tone from brand order by id")
        return [{"id": r[0], "name": r[1], "tone": r[2]} for r in cur.fetchall()]


@app.post("/generate")
def generate(g: GenIn):
    with db() as c, c.cursor() as cur:
        cur.execute("select id,tone from brand where name=%s", (g.brand,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "unknown brand")
    bid, tone = row
    sys = f"You write marketing copy. Brand tone: {tone or 'neutral'}. No preamble, no hashtags."
    payload = {"model": g.model, "messages": [
        {"role": "system", "content": sys},
        {"role": "user", "content": g.brief}], "max_tokens": 300}
    r = httpx.post(f"{LLM}/v1/chat/completions", json=payload,
                   headers={"Authorization": f"Bearer {KEY}"}, timeout=180)
    r.raise_for_status()
    body = r.json()["choices"][0]["message"]["content"].strip()
    with db() as c, c.cursor() as cur:
        cur.execute("insert into draft(brand_id,prompt,body,model) values(%s,%s,%s,%s) returning id",
                    (bid, g.brief, body, g.model))
        did = cur.fetchone()[0]
        c.commit()
    return {"draft_id": did, "brand": g.brand, "body": body}
