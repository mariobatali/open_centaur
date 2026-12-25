"""
Local Multimodal System-1 Decision Engine (Ollama gemma4:12b, $0 API cost)
==========================================================================
Open-weight local multimodal System-1 decision gate:
executes single-token forward passes (`max_tokens=1`, `temperature=0.0`,
`logprobs=True`, `reasoning_effort="none"`) on Ollama `gemma4:12b` (native text,
vision, audio, 256K context) to return calibrated probabilities & expected scores.

Primitives:
  - Noul   : calibrated binary Yes/No probability P(True)
  - Choice : calibrated multi-class distribution over options
  - Score  : continuous expected-value 1..5 rubric score + entropy confidence

A decision requires an unambiguous emitted label with matching token evidence.
On abstention, JSON contains abstained=true, null decision fields and confidence
0.0. The CLI exits 3 if any answer abstains.
Completed decisions (including a negative gate result) exit 0.

Examples:
  # Quick text Noul check
  python sys1.py --state "Build and unit tests passed" --noul "Did the build pass?"

  # Multimodal vision taste gate on a screenshot
  python sys1.py --image screenshot.png --noul "Is the primary CTA clearly legible?"
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import mimetypes
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "gemma4:12b"


def ollama_available(timeout: float = 2.0) -> bool:
    """True when a local Ollama server answers."""
    try:
        with urllib.request.urlopen(f"{OLLAMA_HOST}/api/tags", timeout=timeout):
            return True
    except OSError:
        return False


def _with_state(state: str, body: str) -> str:
    return f"STATE:\n{state}\n\n{body}" if state else body


@dataclass
class Noul:
    """Calibrated binary Yes/No: P(True) compared against threshold."""

    question: str
    threshold: float = 0.5
    kind = "noul"

    @staticmethod
    def empty() -> dict[str, Any]:
        return {"value": None, "probability_true": None}

    def prompts(self, state: str) -> tuple[str, str]:
        return ("System 1 binary classifier. Respond with ONLY one letter: Y or N.",
                _with_state(state, f"QUESTION: {self.question}\nAnswer (Y or N):"))

    def labels(self) -> dict[str, list[str]]:
        return {"True": ["Y", "YES", "TRUE", "1"], "False": ["N", "NO", "FALSE", "0"]}

    def decide(self, dist: dict[str, float]) -> dict[str, Any]:
        value = dist["True"] >= self.threshold
        return {"value": value, "probability_true": round(dist["True"], 4),
                "confidence": round(dist["True"] if value else dist["False"], 4)}


@dataclass
class Choice:
    """Calibrated distribution over lettered options."""

    options: list[str]
    question: str = "Select the single best category."
    kind = "choice"

    @staticmethod
    def empty() -> dict[str, Any]:
        return {"value": None, "distribution": {}}

    def _letters(self) -> list[str]:
        return [chr(ord("A") + i) for i in range(len(self.options))]

    def prompts(self, state: str) -> tuple[str, str]:
        letters = self._letters()
        opts = "\n".join(f"{letter}) {option}" for letter, option in zip(letters, self.options))
        return (f"System 1 classifier. Respond with ONLY one capital letter ({', '.join(letters)}).",
                _with_state(state, f"QUESTION: {self.question}\nOPTIONS:\n{opts}\nLetter:"))

    def labels(self) -> dict[str, list[str]]:
        return {option: [letter, f"{letter})", option.upper()] for letter, option in zip(self._letters(), self.options)}

    def decide(self, dist: dict[str, float]) -> dict[str, Any]:
        best, p = max(dist.items(), key=lambda kv: kv[1])
        return {"value": best, "confidence": round(p, 4), "distribution": {k: round(v, 4) for k, v in dist.items()}}


@dataclass
class Score:
    """Expected 1..5 rubric score, with entropy-based confidence."""

    question: str
    rubric: str = (
        "1 = Completely fails or contradicts the requirement\n"
        "2 = Major issues or missing key elements\n"
        "3 = Partially acceptable\n"
        "4 = Good quality with minor flaws\n"
        "5 = Exemplary and exact"
    )
    kind = "score"

    @staticmethod
    def empty() -> dict[str, Any]:
        return {"raw_score": None, "normalized_score": None, "distribution": {}}

    def prompts(self, state: str) -> tuple[str, str]:
        return ("System 1 rubric grader. Respond with ONLY one digit: 1, 2, 3, 4, or 5.",
                _with_state(state, f"CRITERION: {self.question}\nRUBRIC:\n{self.rubric}\nDigit (1-5):"))

    def labels(self) -> dict[str, list[str]]:
        return {str(d): [str(d)] for d in range(1, 6)}

    def decide(self, dist: dict[str, float]) -> dict[str, Any]:
        probs = {int(k): v for k, v in dist.items()}
        raw = sum(d * p for d, p in probs.items())
        entropy = -sum(p * math.log(p + 1e-12) for p in probs.values() if p > 0)
        return {"raw_score": round(raw, 4), "normalized_score": round((raw - 1.0) / 4.0, 4),
                "confidence": round(max(0.0, min(1.0, 1.0 - entropy / math.log(5.0))), 4),
                "distribution": {d: round(p, 4) for d, p in probs.items()}}


Primitive = Noul | Choice | Score


class LocalDecisionEngine:
    """Single-token logprob System-1 engine backed by local Ollama (gemma4:12b)."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        base_url: str = f"{OLLAMA_HOST}/v1",
        api_key: str = "ollama",
        max_workers: int = 4,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.max_workers = max_workers

    @staticmethod
    def _encode_image(path: str | Path) -> dict[str, Any]:
        p = Path(path)
        mime, _ = mimetypes.guess_type(p.name)
        mime = mime or "image/png"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}

    @staticmethod
    def _encode_audio(path: str | Path) -> dict[str, Any]:
        p = Path(path)
        fmt = p.suffix.lstrip(".").lower() or "wav"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return {"type": "input_audio", "input_audio": {"data": b64, "format": fmt}}

    def _single_token_logprobs(
        self,
        system_prompt: str,
        user_text: str,
        images: list[str | Path] | None = None,
        audios: list[str | Path] | None = None,
        top_logprobs: int = 15,
    ) -> tuple[str, list[dict[str, Any]], float]:
        if images or audios:
            content: Any = [{"type": "text", "text": user_text}]
            for img in images or []:
                content.append(self._encode_image(img))
            for aud in audios or []:
                content.append(self._encode_audio(aud))
        else:
            content = user_text

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            "max_tokens": 1,
            "temperature": 0.0,
            "logprobs": True,
            "top_logprobs": top_logprobs,
            # Critical for Gemma 4 / thinking models: skip <|channel> thinking tokens
            # so token 0 is the calibrated decision token itself.
            "reasoning_effort": "none",
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        latency_ms = (time.perf_counter() - t0) * 1000.0

        try:
            choice = data["choices"][0]
            text = (choice["message"].get("content") or "").strip()
            lp_content = (choice.get("logprobs") or {}).get("content") or []
            top = lp_content[0].get("top_logprobs", []) if lp_content else []
        except (KeyError, IndexError, AttributeError, TypeError):
            return "", [], latency_ms
        return text, top, latency_ms

    @staticmethod
    def _extract_probs(
        top_lp: list[dict[str, Any]],
        target_map: dict[str, list[str]],
        output_text: str,
    ) -> dict[str, float] | None:
        """Require evidence for the emitted token and at least half the mass on supported labels."""
        emitted = output_text.strip().upper()
        labels = [label for label, aliases in target_map.items() if emitted in aliases]
        if len(labels) != 1:
            return None
        raw = {label: 0.0 for label in target_map}
        emitted_supported = False
        if not isinstance(top_lp, list):
            return None
        seen = set()
        for entry in top_lp:
            if not isinstance(entry, dict) or not isinstance(entry.get("token"), str) or entry["token"] in seen:
                return None
            seen.add(entry["token"])
            token = entry["token"].strip().upper()
            lp = entry.get("logprob")
            if isinstance(lp, bool) or not isinstance(lp, (int, float)) or not math.isfinite(lp) or lp > 0:
                continue
            prob = math.exp(lp)
            if token == emitted and prob > 0:
                emitted_supported = True
            for label, aliases in target_map.items():
                if token in aliases:
                    raw[label] += prob
        total = sum(raw.values())
        if not emitted_supported or total < 0.5 or total > 1.000001:
            return None
        return {label: weight / total for label, weight in raw.items()}

    def evaluate(
        self,
        questions: dict[str, Primitive],
        state: str | dict[str, Any] = "",
        images: list[str | Path] | None = None,
        audios: list[str | Path] | None = None,
    ) -> dict[str, Any]:
        state_str = json.dumps(state, indent=2, ensure_ascii=False) if not isinstance(state, str) else state

        def run_one(item: tuple[str, Primitive]) -> tuple[str, dict[str, Any]]:
            key, q = item
            if not isinstance(q, (Noul, Choice, Score)):
                raise TypeError(f"Unsupported primitive: {type(q)}")
            system_prompt, user_prompt = q.prompts(state_str)
            text, top, ms = self._single_token_logprobs(system_prompt, user_prompt, images=images, audios=audios)
            dist = self._extract_probs(top, q.labels(), text)
            if dist is None:
                return key, {"type": q.kind, "abstained": True, "confidence": 0.0, **q.empty(),
                             "latency_ms": round(ms, 1)}
            return key, {"type": q.kind, "abstained": False, **q.decide(dist), "latency_ms": round(ms, 1)}

        t0 = time.perf_counter()
        answers: dict[str, Any] = {}
        with ThreadPoolExecutor(max_workers=min(self.max_workers, max(1, len(questions)))) as pool:
            for k, ans in pool.map(run_one, questions.items()):
                answers[k] = ans
        return {
            "model": self.model,
            "total_latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "answers": answers,
        }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Local multimodal System-1 decision engine (Ollama gemma4:12b)",
                                 epilog="Exit 3 on abstention. Completed decisions, including rejection, exit 0.")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--state", default="", help="Text state (or '-' to read stdin)")
    ap.add_argument("--image", action="append", default=[], help="Image path (repeatable)")
    ap.add_argument("--audio", action="append", default=[], help="Audio path (repeatable)")
    ap.add_argument("--noul", action="append", default=[], help="Yes/No question (repeatable)")
    ap.add_argument("--score", action="append", default=[], help="1-5 rubric question (repeatable)")
    args = ap.parse_args(argv)

    state = sys.stdin.read() if args.state == "-" else args.state
    questions: dict[str, Primitive] = {}
    for i, q in enumerate(args.noul, 1):
        questions[f"noul_{i}"] = Noul(q)
    for i, q in enumerate(args.score, 1):
        questions[f"score_{i}"] = Score(q)

    if not questions:
        ap.error("Provide --noul or --score")

    eng = LocalDecisionEngine(model=args.model)
    res = eng.evaluate(questions, state=state, images=args.image, audios=args.audio)
    abstained = any(answer["abstained"] for answer in res["answers"].values())
    print(json.dumps(res, indent=2))
    if abstained:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
