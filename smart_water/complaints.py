"""Complaint classification, routing and incident grouping (design section 5).

Step 1: TF-IDF + Logistic Regression predicts the category -> team.
Step 2: within a category and time window, TF-IDF cosine similarity (or a
        shared error code) suggests tickets that may share a root cause.
Step 3 (workflow.py): admin confirms the incident and resolves it collectively.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import classification_report, f1_score
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.pipeline import Pipeline

from . import config
from .data import normalize_complaint_text

ERROR_CODE_RE = re.compile(r"\b(?:err(?:or)?|e)[-_ ]?\d{2,5}\b", re.I)
TOKEN_PATTERN = r"(?u)\b[\w\-\[\]']+\b"   # keeps error codes like err-504


def error_codes(text: str) -> set[str]:
    """'ERR-504', 'error 504' and 'E504' all normalise to 'err504'."""
    return {"err" + re.sub(r"\D", "", m) for m in ERROR_CODE_RE.findall(text or "")}


# Affected-service lexicon (design: "shared error code or affected service
# where available"). Lets paraphrases such as "billing PDF fails to open" and
# "unable to download my invoice" be linked although they share few words.
SERVICE_KEYWORDS = {
    "invoice_access": ("invoice", "pdf", "download", "portal", "bill"),
    "login": ("login", "log in", "password", "sign in", "otp"),
    "payment": ("payment", "pay ", "upi", "card"),
    "water_supply": ("no water", "supply", "pressure", "intermittent", "connection"),
    "meter_device": ("meter", "reading", "display"),
}


def affected_services(text_norm: str) -> set[str]:
    return {svc for svc, kws in SERVICE_KEYWORDS.items() if any(k in text_norm for k in kws)}


def is_urgent(text_norm: str) -> bool:
    return any(k in text_norm for k in config.URGENT_KEYWORDS)


@dataclass
class Routing:
    category: str
    confidence: float
    team: str
    urgent: bool
    needs_manual_triage: bool
    reasons: list[str]
    probabilities: dict[str, float]


class ComplaintModel:
    def __init__(self, min_confidence: float = config.MIN_CONFIDENCE):
        self.clf = Pipeline([
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, token_pattern=TOKEN_PATTERN)),
            ("lr", LogisticRegression(max_iter=2000, C=5.0, class_weight="balanced")),
        ])
        # Separate vectorizer for similarity (unigrams + bigrams, no labels needed).
        self.sim_vec = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, token_pattern=TOKEN_PATTERN)
        self.min_confidence = min_confidence
        self.similarity_threshold = config.DEFAULT_SIMILARITY_THRESHOLD
        self.window_hours = config.GROUP_WINDOW_HOURS
        self.min_group_size = config.GROUP_MIN_SIZE
        self.model_version = config.MODEL_VERSION

    # ---- Step 1 ---------------------------------------------------------
    def fit(self, texts: list[str], categories: list[str]) -> "ComplaintModel":
        norm = [normalize_complaint_text(t) for t in texts]
        self.clf.fit(norm, categories)
        self.sim_vec.fit(norm)
        return self

    def predict_proba(self, texts: list[str]) -> pd.DataFrame:
        norm = [normalize_complaint_text(t) for t in texts]
        return pd.DataFrame(self.clf.predict_proba(norm), columns=self.clf.classes_)

    def route(self, text: str) -> Routing:
        norm = normalize_complaint_text(text)
        proba = self.predict_proba([text]).iloc[0]
        cat, conf = str(proba.idxmax()), float(proba.max())
        urgent = is_urgent(norm)
        reasons = [f"predicted '{cat}' with confidence {conf:.2f}"]
        low = conf < self.min_confidence or not norm
        if low:
            reasons.append(f"confidence below {self.min_confidence:.2f} -> manual triage")
        if urgent:
            reasons.append("urgent keywords detected -> manual triage with high priority")
        return Routing(cat, round(conf, 4), config.CATEGORY_TO_TEAM.get(cat, "Customer support"),
                       urgent, low or urgent, reasons,
                       {k: round(float(v), 4) for k, v in proba.items()})

    # ---- Step 2 ---------------------------------------------------------
    def similarity(self, texts_a: list[str], texts_b: list[str]) -> np.ndarray:
        na = [normalize_complaint_text(t) for t in texts_a]
        nb = [normalize_complaint_text(t) for t in texts_b]
        sim = cosine_similarity(self.sim_vec.transform(na), self.sim_vec.transform(nb))
        sa, sb = [affected_services(t) for t in na], [affected_services(t) for t in nb]
        w = config.SERVICE_MATCH_SIMILARITY
        for i, a in enumerate(sa):
            if a:
                for j, b in enumerate(sb):
                    if a & b and sim[i, j] < w:
                        sim[i, j] = w     # same affected service
        ca, cb = [error_codes(t) for t in na], [error_codes(t) for t in nb]
        for i, a in enumerate(ca):
            if a:
                for j, b in enumerate(cb):
                    if a & b:
                        sim[i, j] = 1.0   # a shared error code is strong evidence
        return sim

    def decide_group(self, sims: list[float], recent_groups: list[str | None],
                     threshold: float | None = None) -> tuple[str, list[int]]:
        """Shared (batch + live) rule for one new ticket.

        sims / recent_groups describe earlier tickets of the same predicted
        category inside the time window (group = open candidate incident id).
        Returns (action, neighbour indexes) where action is
        'join:<group>', 'new' (start a candidate incident with the ungrouped
        neighbours) or 'none'.
        """
        thr = self.similarity_threshold if threshold is None else threshold
        nbrs = [i for i, s in enumerate(sims) if s >= thr]
        grouped = [recent_groups[i] for i in nbrs if recent_groups[i]]
        if grouped:
            # Join the incident with the most similar linked neighbours.
            best = max(set(grouped), key=grouped.count)
            return f"join:{best}", nbrs
        if len(nbrs) + 1 >= self.min_group_size:
            return "new", nbrs
        return "none", nbrs

    def group(self, df: pd.DataFrame, threshold: float | None = None) -> pd.Series:
        """Causal batch grouping that replays tickets in time order with the
        same rule used live. df: complaint_id, created_at_ist, category,
        complaint_text. Returns complaint_id -> candidate id (or None)."""
        window = pd.Timedelta(hours=self.window_hours)
        assign: dict[str, str | None] = {c: None for c in df["complaint_id"]}
        n_groups = 0
        for _, g in df.sort_values("created_at_ist").groupby("category"):
            ids, ts = g["complaint_id"].tolist(), g["created_at_ist"].tolist()
            sim = self.similarity(g["complaint_text"].tolist(), g["complaint_text"].tolist())
            lo = 0
            for i in range(len(ids)):
                while ts[i] - ts[lo] > window:
                    lo += 1
                recent = list(range(lo, i))
                action, nbrs = self.decide_group([sim[i, j] for j in recent],
                                                 [assign[ids[j]] for j in recent], threshold)
                if action.startswith("join:"):
                    assign[ids[i]] = action[5:]
                elif action == "new":
                    n_groups += 1
                    gid = f"CAND-{n_groups:03d}"
                    assign[ids[i]] = gid
                    for k in nbrs:
                        if assign[ids[recent[k]]] is None:
                            assign[ids[recent[k]]] = gid
        return pd.Series(assign, dtype=object)


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
def classification_metrics(y_true, y_pred) -> dict:
    rep = classification_report(y_true, y_pred, output_dict=True, zero_division=0)
    return {
        "macro_f1": round(float(f1_score(y_true, y_pred, average="macro")), 4),
        "accuracy": round(float(rep["accuracy"]), 4),
        "per_class": {k: {m: round(float(v[m]), 4) for m in ("precision", "recall", "f1-score", "support")}
                      for k, v in rep.items() if k in config.CATEGORY_TO_TEAM},
    }


def pairwise_grouping_metrics(pred_groups: pd.Series, true_groups: pd.Series) -> dict:
    """Pairwise precision/recall: a pair is positive when both tickets share a
    group. Tickets without a group are singletons."""
    def pairs(s: pd.Series) -> set:
        out = set()
        for _, members in s.dropna().groupby(s.dropna()):
            ids = sorted(members.index)
            out |= {(a, b) for i, a in enumerate(ids) for b in ids[i + 1:]}
        return out
    p, t = pairs(pred_groups), pairs(true_groups)
    tp = len(p & t)
    prec = tp / len(p) if p else 0.0
    rec = tp / len(t) if t else 0.0
    return {"pairwise_precision": round(prec, 4), "pairwise_recall": round(rec, 4),
            "pairwise_f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0,
            "predicted_groups": int(pred_groups.nunique()), "true_groups": int(true_groups.nunique())}


def tune_similarity(model: ComplaintModel, df: pd.DataFrame, true_groups: pd.Series) -> tuple[float, list]:
    curve, best, best_f1 = [], model.similarity_threshold, -1.0
    for thr in np.arange(0.2, 0.95, 0.05):
        met = pairwise_grouping_metrics(model.group(df, thr), true_groups)
        curve.append({"threshold": round(float(thr), 2), **met})
        if met["pairwise_f1"] >= best_f1 - 1e-9:   # ties -> stricter threshold
            best, best_f1 = round(float(thr), 2), met["pairwise_f1"]
    return best, curve
