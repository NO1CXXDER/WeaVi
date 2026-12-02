"""Source-grounded extraction profiles. Keys pair canonical node kinds with map levels."""
import re

PROFILES = {
    "empirical": {
        "name": "실증 연구", "layers": ["주장", "관측 결과", "연구 조건·방법"],
        "roles": {"claim:1": "주장", "evidence:2": "관측 결과", "method:3": "측정 방법",
                  "assumption:3": "연구 조건", "limitation:3": "한계"},
        "instruction": "Separate measured outcomes from interpretations. Include units, comparison groups and experimental conditions. Link methods and conditions to the observations they qualify, and observations to conclusions.",
    },
    "review": {
        "name": "리뷰 논문", "layers": ["종합 결론", "합의·불일치", "개별 연구의 발견"],
        "roles": {"claim:1": "종합 결론", "claim:2": "합의점", "limitation:2": "불일치",
                  "evidence:3": "개별 연구 결과"},
        "instruction": "Distinguish the review authors' synthesis from findings attributed to individual cited studies. Name the cited study in the summary when available. Trace agreements and disagreements to the specific studies behind them.",
    },
    "theoretical": {
        "name": "이론 연구", "layers": ["핵심 명제", "중간 명제·추론", "정의·가정"],
        "roles": {"claim:1": "핵심 명제", "claim:2": "중간 명제", "evidence:2": "추론 단계",
                  "definition:3": "정의", "assumption:3": "가정"},
        "instruction": "Preserve dependencies and the scope of the theorem. Connect assumptions and definitions to intermediate arguments and the propositions that depend on them. Never supply missing proof steps.",
    },
}

_PATTERNS = {
    "review": r"systematic review|scoping review|meta.analysis|literature review|we review|체계적\s*(문헌|고찰)|메타\s*분석|문헌\s*(고찰|리뷰)",
    "theoretical": r"we prove|our theorem|we derive|theoretical (model|analysis)|정리를 증명|이론적 모형|수학적 증명|본 연구.{0,20}증명",
    "empirical": r"we (measured|experimented|evaluated)|randomized trial|experimental results|participants|실험 결과|측정하였다|설문\s*조사|실험을 수행",
}


def recommend(title, pages):
    excerpt = title + "\n" + "\n".join(pages[:2])[:3500]
    scores = {key: len(re.findall(pattern, excerpt, re.I)) for key, pattern in _PATTERNS.items()}
    winners = [key for key, score in scores.items() if score == max(scores.values()) and score]
    return winners[0] if len(winners) == 1 else None
