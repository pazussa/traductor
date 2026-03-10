from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from openai import OpenAI

if TYPE_CHECKING:
    from live_reply_assistant.rag.vector_store import RetrievedChunk


@dataclass(slots=True)
class GroqConfig:
    api_key: str
    model: str
    temperature: float = 0.34
    max_tokens: int = 520
    min_words_per_option: int = 28
    max_words_per_option: int = 60
    max_chunks_in_prompt: int = 8
    max_chars_per_chunk: int = 1400


class GroqReplyGenerator:
    _QUESTION_PATTERN = re.compile(r"[^.?!\n]{10,240}\?")
    _TOKEN_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{2,}")
    _SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?])\s+|\n+")
    _ANCHOR_PATTERN = re.compile(
        r"\b(?:19\d{2}|20\d{2}|Q[1-4]|[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){0,2}|\d+(?:\.\d+)?%?)\b"
    )
    _STOPWORDS = {
        "about",
        "after",
        "again",
        "also",
        "being",
        "could",
        "every",
        "from",
        "have",
        "into",
        "just",
        "more",
        "only",
        "other",
        "over",
        "some",
        "than",
        "that",
        "their",
        "there",
        "these",
        "they",
        "this",
        "very",
        "what",
        "when",
        "where",
        "which",
        "while",
        "with",
        "would",
        "your",
    }
    _ANCHOR_BANLIST = {
        "The",
        "This",
        "That",
        "When",
        "Where",
        "What",
        "Why",
        "How",
        "And",
        "But",
        "You",
        "We",
        "They",
        "I",
    }

    def __init__(self, config: GroqConfig) -> None:
        if not config.api_key:
            raise ValueError("Falta GROQ_API_KEY en .env")

        self._config = config
        self._client = OpenAI(
            api_key=config.api_key,
            base_url="https://api.groq.com/openai/v1",
        )

    def suggest(
        self,
        *,
        live_context: str,
        retrieved_chunks: list["RetrievedChunk"],
        style: str,
    ) -> list[str]:
        selected_chunks = self._select_chunks_for_prompt(
            retrieved_chunks,
            live_context=live_context,
        )
        kb_context = self._format_chunks(
            selected_chunks,
            live_context=live_context,
        )
        focus_prompt = self._extract_focus_prompt(live_context)
        anchor_hints = self._collect_anchor_hints(live_context, selected_chunks)
        min_words, max_words = self._target_word_range(style)
        anchor_rule = (
            "- each option must include at least one concrete anchor from the live context and one from KB excerpts"
            if selected_chunks
            else "- each option must include at least one concrete anchor from the live context"
        )

        messages = [
            {
                "role": "system",
                "content": (
                    "You are a high-signal live conversation copilot for English replies.\n"
                    "Your output must be concrete, sharp, and naturally human.\n"
                    "Avoid generic advice, filler wording, and obvious statements.\n"
                    "Use evidence from the provided excerpts whenever available, then add a smart implication.\n"
                    "If evidence is weak, state one short uncertainty note and still deliver a practical response."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Conversation context (possibly noisy live text):\n{live_context}\n\n"
                    f"Primary conversational goal:\n{focus_prompt}\n\n"
                    f"Potential anchors (names, dates, metrics, entities):\n{anchor_hints}\n\n"
                    f"Knowledge base excerpts:\n{kb_context}\n\n"
                    f"Style requested: {style}\n\n"
                    "Return exactly 3 response options in English.\n"
                    "Design the 3 options with different strategy:\n"
                    "1) Direct and useful answer.\n"
                    "2) Insightful angle (non-obvious implication, trade-off, or strategic point).\n"
                    "3) Natural continuation that keeps the conversation moving (can include one light follow-up question).\n"
                    "Rules:\n"
                    f"- each option between {min_words} and {max_words} words\n"
                    f"{anchor_rule}\n"
                    "- option 1 must answer the primary goal in the first sentence\n"
                    "- keep each option high-signal; avoid background exposition unless it changes the decision\n"
                    "- each option must include at least one actionable or strategic idea (not just explanation)\n"
                    "- sound natural and conversational, not robotic\n"
                    "- start with substance, not with generic openers like: "
                    "'It depends', 'Generally speaking', 'Overall', 'In conclusion'\n"
                    "- avoid repeating the same sentence structure across all 3 options\n"
                    "- avoid repeating the same claim in different wording\n"
                    "- no markdown\n"
                    "- one line per option\n"
                    "- format:\n"
                    "1) ...\n2) ...\n3) ..."
                ),
            },
        ]

        completion = self._client.chat.completions.create(
            model=self._config.model,
            messages=messages,
            temperature=self._config.temperature,
            max_tokens=self._config.max_tokens,
        )
        raw_output = (completion.choices[0].message.content or "").strip()
        return self._parse_options(raw_output)

    def summarize_context(
        self,
        *,
        live_context: str,
        max_words: int = 20,
    ) -> str:
        compact = " ".join(live_context.split())
        if not compact:
            return ""

        messages = [
            {
                "role": "system",
                "content": (
                    "You compress live caption context into one short paste-ready sentence.\n"
                    "Use simple words and keep only the key topic, intent, names, numbers, and latest ask.\n"
                    "Write in the same language as the input.\n"
                    "Do not add advice, bullets, quotes, labels, or markdown."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Live caption context:\n{compact}\n\n"
                    f"Return one concise summary with at most {max_words} words."
                ),
            },
        ]

        completion = self._client.chat.completions.create(
            model=self._config.model,
            messages=messages,
            temperature=min(self._config.temperature, 0.2),
            max_tokens=min(self._config.max_tokens, 72),
        )
        return (completion.choices[0].message.content or "").strip()

    def transcribe_ocr_context(
        self,
        *,
        live_context: str,
        max_words: int = 80,
    ) -> str:
        compact = " ".join(live_context.split())
        if not compact:
            return ""

        messages = [
            {
                "role": "system",
                "content": (
                    "You clean noisy OCR captions into a faithful transcript.\n"
                    "Keep the same language as the input.\n"
                    "Fix only obvious OCR mistakes, broken spacing, and split words when the correction is highly likely.\n"
                    "Do not summarize.\n"
                    "Do not answer.\n"
                    "Do not add explanations, labels, bullets, or markdown.\n"
                    "Return only the cleaned transcript."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Noisy OCR caption block:\n{compact}\n\n"
                    f"Return one cleaned transcript with at most {max_words} words."
                ),
            },
        ]

        completion = self._client.chat.completions.create(
            model=self._config.model,
            messages=messages,
            temperature=min(self._config.temperature, 0.12),
            max_tokens=min(self._config.max_tokens, max(96, max_words * 2)),
        )
        return (completion.choices[0].message.content or "").strip()

    def _target_word_range(self, style: str) -> tuple[int, int]:
        lowered = style.lower()
        if "concise" in lowered or "brief" in lowered:
            return (18, 36)
        if "detailed" in lowered:
            return (40, 85)
        return (self._config.min_words_per_option, self._config.max_words_per_option)

    def _extract_focus_prompt(self, live_context: str) -> str:
        compact = " ".join(live_context.split())
        if not compact:
            return "No clear question detected yet."

        question_hits = self._QUESTION_PATTERN.findall(compact)
        if question_hits:
            return question_hits[-1].strip()

        sentences = [
            sentence.strip()
            for sentence in self._SENTENCE_SPLIT_PATTERN.split(compact)
            if sentence.strip()
        ]
        if not sentences:
            return compact[-220:]
        for sentence in reversed(sentences):
            if len(sentence) >= 18:
                return sentence[:220]
        return sentences[-1][:220]

    def _collect_anchor_hints(
        self,
        live_context: str,
        chunks: list[RetrievedChunk],
    ) -> str:
        anchors: list[str] = []
        anchors.extend(self._extract_anchors(live_context))
        for chunk in chunks[:4]:
            anchors.extend(self._extract_anchors(chunk.text))

        deduped: list[str] = []
        seen = set()
        for anchor in anchors:
            key = anchor.lower()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(anchor)
            if len(deduped) >= 12:
                break

        if not deduped:
            return "No clear anchors detected."
        return ", ".join(deduped)

    def _extract_anchors(self, text: str) -> list[str]:
        if not text.strip():
            return []

        candidates = self._ANCHOR_PATTERN.findall(text)
        anchors: list[str] = []
        for candidate in candidates:
            token = candidate.strip()
            if not token:
                continue
            if token in self._ANCHOR_BANLIST:
                continue
            anchors.append(token)
        return anchors

    def _select_chunks_for_prompt(
        self,
        chunks: list[RetrievedChunk],
        *,
        live_context: str,
    ) -> list[RetrievedChunk]:
        if not chunks:
            return []

        query_terms = self._extract_terms(live_context)
        ranked = sorted(
            chunks,
            key=lambda chunk: self._combined_chunk_score(chunk, query_terms),
            reverse=True,
        )
        selected: list[RetrievedChunk] = []
        source_counts: dict[str, int] = {}
        distinct_sources = len({chunk.source for chunk in ranked})
        per_source_cap = (
            3 if distinct_sources > 1 else self._config.max_chunks_in_prompt
        )

        for chunk in ranked:
            already_from_source = source_counts.get(chunk.source, 0)
            if already_from_source >= per_source_cap:
                continue
            selected.append(chunk)
            source_counts[chunk.source] = already_from_source + 1
            if len(selected) >= self._config.max_chunks_in_prompt:
                break

        return selected

    def _combined_chunk_score(self, chunk: RetrievedChunk, query_terms: set[str]) -> float:
        semantic_score = max(float(chunk.score), 0.0)
        if not query_terms:
            return semantic_score

        chunk_terms = self._extract_terms(chunk.text)
        if not chunk_terms:
            return semantic_score

        overlap = len(query_terms & chunk_terms) / float(len(query_terms))
        return (semantic_score * 0.82) + (overlap * 0.18)

    def _extract_terms(self, text: str) -> set[str]:
        terms = {token.lower() for token in self._TOKEN_PATTERN.findall(text)}
        return {token for token in terms if token not in self._STOPWORDS}

    def _format_chunks(self, chunks: list[RetrievedChunk], *, live_context: str) -> str:
        if not chunks:
            return "No relevant knowledge found."

        query_terms = self._extract_terms(live_context)
        lines: list[str] = []
        for idx, chunk in enumerate(chunks, start=1):
            snippet = self._extract_focus_snippet(
                chunk.text,
                query_terms=query_terms,
                max_chars=self._config.max_chars_per_chunk,
            )
            lines.append(
                f"[{idx}] relevance={chunk.score:.3f} source={chunk.source} chunk_id={chunk.chunk_id}\n{snippet}"
            )
        return "\n\n".join(lines)

    def _extract_focus_snippet(
        self,
        text: str,
        *,
        query_terms: set[str],
        max_chars: int,
    ) -> str:
        compact = " ".join(text.split())
        if not compact:
            return ""
        if len(compact) <= max_chars and not query_terms:
            return compact

        sentences = [
            sentence.strip()
            for sentence in self._SENTENCE_SPLIT_PATTERN.split(compact)
            if sentence.strip()
        ]
        if not sentences:
            return compact[:max_chars]

        scored: list[tuple[float, int, str]] = []
        for idx, sentence in enumerate(sentences):
            sentence_terms = self._extract_terms(sentence)
            overlap = len(sentence_terms & query_terms) if query_terms else 0
            has_number = 0.45 if re.search(r"\d", sentence) else 0.0
            has_named_entity = 0.35 if re.search(r"\b[A-Z][a-z]{2,}\b", sentence) else 0.0
            score = float(overlap) + has_number + has_named_entity
            scored.append((score, idx, sentence))

        top_sentences = sorted(
            scored,
            key=lambda item: item[0],
            reverse=True,
        )[:3]
        top_sentences.sort(key=lambda item: item[1])
        merged = " ".join(item[2] for item in top_sentences if item[2]).strip()
        if not merged:
            merged = compact
        return merged[:max_chars]

    @staticmethod
    def _parse_options(raw: str) -> list[str]:
        numbered = re.findall(
            r"^\s*\d+[\).]\s*(.+?)(?=^\s*\d+[\).]\s*|\Z)",
            raw,
            flags=re.MULTILINE | re.DOTALL,
        )
        cleaned_numbered = [" ".join(item.split()) for item in numbered if item.strip()]
        if len(cleaned_numbered) >= 3:
            return cleaned_numbered[:3]

        lines = [line.strip("- ").strip() for line in raw.splitlines() if line.strip()]
        if len(lines) >= 3:
            return lines[:3]

        fallback = raw.strip()
        if fallback:
            return [fallback]
        return ["Could you share a bit more detail so I can answer accurately?"]
