"""전사 결과(문장)와 화자 분리 결과(구간)를 합쳐 '화자별 발언'을 만든다. (순수 파이썬)"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Optional

from .models import UNKNOWN_SPEAKER, Segment, SpeakerTurn, Word


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def speaker_for_span(
    start: float, end: float, turns: list[SpeakerTurn], max_gap: float = 1.0
) -> str:
    """[start, end] 와 가장 오래 겹치는 화자를 반환. 겹침이 없으면 max_gap 초 이내 가장 가까운 화자."""
    totals: dict[str, float] = defaultdict(float)
    for t in turns:
        ov = _overlap(start, end, t.start, t.end)
        if ov > 0:
            totals[t.speaker] += ov
    if totals:
        return max(totals, key=totals.get)

    mid = (start + end) / 2
    best_speaker, best_dist = UNKNOWN_SPEAKER, float("inf")
    for t in turns:
        dist = 0.0 if t.start <= mid <= t.end else min(abs(mid - t.start), abs(mid - t.end))
        if dist < best_dist:
            best_speaker, best_dist = t.speaker, dist
    return best_speaker if best_dist <= max_gap else UNKNOWN_SPEAKER


@dataclass
class _Run:
    speaker: str
    words: list[Word]


def _merge_adjacent(runs: list[_Run]) -> list[_Run]:
    merged: list[_Run] = []
    for run in runs:
        if merged and merged[-1].speaker == run.speaker:
            merged[-1].words.extend(run.words)
        else:
            merged.append(_Run(run.speaker, list(run.words)))
    return merged


def _smooth_runs(runs: list[_Run], min_run_words: int) -> list[_Run]:
    """A-B-A 처럼 양쪽이 같은 화자로 둘러싸인 아주 짧은 조각(경계 오차)은 주변 화자로 흡수."""
    runs = _merge_adjacent(runs)
    changed = True
    while changed:
        changed = False
        for i in range(1, len(runs) - 1):
            if len(runs[i].words) < min_run_words and runs[i - 1].speaker == runs[i + 1].speaker:
                runs[i].speaker = runs[i - 1].speaker
                changed = True
        if changed:
            runs = _merge_adjacent(runs)
    return runs


def _assign_with_words(
    seg: Segment, turns: list[SpeakerTurn], max_gap: float, min_run_words: int
) -> list[Segment]:
    speakers: list[Optional[str]] = []
    for w in seg.words:
        if w.start is not None and w.end is not None:
            spk = speaker_for_span(w.start, w.end, turns, max_gap)
            speakers.append(None if spk == UNKNOWN_SPEAKER else spk)
        else:
            speakers.append(None)

    # 시간 정보가 없는 단어(숫자 등)는 앞 → 뒤 단어의 화자를 따라간다
    last: Optional[str] = None
    for i, s in enumerate(speakers):
        if s is None:
            speakers[i] = last
        else:
            last = s
    nxt: Optional[str] = None
    for i in range(len(speakers) - 1, -1, -1):
        if speakers[i] is None:
            speakers[i] = nxt
        else:
            nxt = speakers[i]

    if any(s is None for s in speakers):  # 단어 단위로 판단할 근거가 없음 → 문장 단위로
        return [replace(seg, speaker=speaker_for_span(seg.start, seg.end, turns, max_gap))]

    runs = _smooth_runs([_Run(s, [w]) for s, w in zip(speakers, seg.words)], min_run_words)
    if len(runs) == 1:  # 화자 전환 없음 → 원문·시간 그대로 유지
        return [replace(seg, speaker=runs[0].speaker)]

    out: list[Segment] = []
    for run in runs:
        starts = [w.start for w in run.words if w.start is not None]
        ends = [w.end for w in run.words if w.end is not None]
        out.append(
            Segment(
                start=min(starts) if starts else seg.start,
                end=max(ends) if ends else seg.end,
                text=" ".join(w.word for w in run.words),
                speaker=run.speaker,
                words=run.words,
            )
        )
    return out


def assign_speakers(
    segments: list[Segment],
    turns: list[SpeakerTurn],
    split_by_words: bool = True,
    max_gap: float = 1.0,
    min_run_words: int = 2,
) -> list[Segment]:
    """각 문장에 화자를 배정한다.

    split_by_words=True 이면 한 문장 안에서 화자가 바뀌는 경우(끼어들기 등) 단어 경계로 문장을 나눈다.
    """
    result: list[Segment] = []
    for seg in segments:
        if split_by_words and seg.words:
            result.extend(_assign_with_words(seg, turns, max_gap, min_run_words))
        else:
            result.append(replace(seg, speaker=speaker_for_span(seg.start, seg.end, turns, max_gap)))
    return result


def group_turns(segments: list[Segment], max_gap: float = 2.0) -> list[Segment]:
    """같은 화자의 연속 문장을 하나의 '발언'으로 묶는다(간격이 max_gap 초 이하일 때)."""
    turns: list[Segment] = []
    for seg in segments:
        if turns and turns[-1].speaker == seg.speaker and seg.start - turns[-1].end <= max_gap:
            prev = turns[-1]
            turns[-1] = Segment(
                start=prev.start,
                end=max(prev.end, seg.end),
                text=f"{prev.text} {seg.text}".strip(),
                speaker=prev.speaker,
                words=prev.words + seg.words,
            )
        else:
            turns.append(replace(seg, words=list(seg.words)))
    return turns


def default_speaker_labels(segments: list[Segment]) -> dict[str, str]:
    """처음 등장한 순서대로 'SPEAKER_00' → '화자 1' 형태의 표시 이름을 만든다."""
    labels: dict[str, str] = {}
    n = 0
    for seg in segments:
        spk = seg.speaker
        if spk is None or spk in labels:
            continue
        if spk == UNKNOWN_SPEAKER:
            labels[spk] = "미확인"
        else:
            n += 1
            labels[spk] = f"화자 {n}"
    return labels


def apply_names(segments: list[Segment], names: dict[str, str]) -> list[Segment]:
    return [replace(s, speaker=names.get(s.speaker, s.speaker) if s.speaker else None) for s in segments]


def speaker_stats(segments: list[Segment]) -> dict[str, dict[str, float]]:
    stats: dict[str, dict[str, float]] = {}
    for s in segments:
        key = s.speaker or "-"
        d = stats.setdefault(key, {"sentences": 0, "seconds": 0.0, "chars": 0})
        d["sentences"] += 1
        d["seconds"] += s.duration
        d["chars"] += len(s.text)
    return stats
