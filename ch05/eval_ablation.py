import argparse
import json
import os
from dotenv import load_dotenv
from openai import OpenAI
from rag_v2 import retrieve_v2
from desk import build_rag_prompt, RAG_SYSTEM_MSG

load_dotenv()

CONFIGS = [
    ("1. Structure-aware (dense only)",    dict(use_hybrid=False, use_rerank=False, prefer_latest=False)),
    ("2. + Hybrid (BM25 + RRF)",           dict(use_hybrid=True,  use_rerank=False, prefer_latest=False)),
    ("3. + Cross-Encoder Rerank (20->5)",  dict(use_hybrid=True,  use_rerank=True,  prefer_latest=False)),
    ("4. + Latest-Date Preference",        dict(use_hybrid=True,  use_rerank=True,  prefer_latest=True)),
]


def make_client() -> OpenAI:
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    return OpenAI(api_key=api_key, base_url=base_url)


def judge_faithfulness(client: OpenAI, model: str, context: str, answer: str) -> float:
    """Return 1.0 if every claim in answer is supported by context, else 0.0."""
    resp = client.chat.completions.create(
        model=model,
        temperature=0,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a strict faithfulness judge. Given CONTEXT and ANSWER, "
                    "reply with ONLY '1' if every factual claim in ANSWER is directly supported "
                    "by CONTEXT (or if ANSWER is 'not in the documents' when unsupported), else '0'."
                ),
            },
            {"role": "user", "content": f"CONTEXT:\n{context}\n\nANSWER:\n{answer}"},
        ],
    )
    verdict = (resp.choices[0].message.content or "0").strip()
    return 1.0 if verdict.startswith("1") else 0.0


def evaluate(golden_path: str, judge: bool, model: str):
    golden = json.loads(open(golden_path, encoding="utf-8").read())
    client = make_client() if judge else None

    header = "| Configuration | Recall@5 | MRR@5 |" + (" Faithfulness |" if judge else "")
    sep = "|---|---:|---:|" + ("---:|" if judge else "")
    print(header)
    print(sep)

    for name, kwargs in CONFIGS:
        hits = 0
        rr_sum = 0.0
        faith_sum = 0.0

        for row in golden:
            results = retrieve_v2(row["question"], k=5, **kwargs)
            expected = set(row["expected_sources"])
            got = [r["source"] for r in results]

            rank = next((i + 1 for i, s in enumerate(got) if s in expected), None)
            if rank:
                hits += 1
                rr_sum += 1.0 / rank

            if judge and client:
                prompt = build_rag_prompt(row["question"], results)
                ans_resp = client.chat.completions.create(
                    model=model,
                    temperature=0,
                    messages=[
                        {"role": "system", "content": RAG_SYSTEM_MSG},
                        {"role": "user", "content": prompt},
                    ],
                )
                answer = ans_resp.choices[0].message.content or ""
                ctx = "\n\n".join(r["text"] for r in results)
                faith_sum += judge_faithfulness(client, model, ctx, answer)

        n = len(golden)
        line = f"| {name} | {hits / n:.3f} | {rr_sum / n:.3f} |"
        if judge:
            line += f" {faith_sum / n:.3f} |"
        print(line)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--golden", default="golden_set.json")
    p.add_argument("--judge", action="store_true", help="Also score LLM-judged faithfulness")
    p.add_argument("--model", default=os.environ.get("LLM_MODEL", "openai/gpt-oss-20b"))
    args = p.parse_args()
    evaluate(args.golden, args.judge, args.model)