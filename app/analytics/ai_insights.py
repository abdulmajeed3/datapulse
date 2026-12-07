"""AI-powered dataset insights using the Anthropic API."""

from __future__ import annotations

import json
import uuid

import anthropic

from app.schemas.dataset import (
    ColumnLabelSuggestion,
    InsightResponse,
    QualityResponse,
    StatisticsResponse,
)

_MAX_TOP_VALUES = 5
_MAX_FINDINGS = 8


def _quality_text(quality: QualityResponse) -> str:
    lines: list[str] = [
        f"Rows: {quality.total_rows:,}  |  Duplicates: {quality.duplicate_rows:,}",
    ]
    for finding in quality.findings[:_MAX_FINDINGS]:
        lines.append(f"  [{finding.level.upper()}] {finding.message}")
    return "\n".join(lines)


def _stats_text(statistics: StatisticsResponse) -> str:
    lines: list[str] = []
    for col in statistics.columns:
        if col.numeric:
            n = col.numeric
            if n.mean is not None:
                lines.append(
                    f"  {col.name} (numeric): mean={n.mean:.4g}, "
                    f"range=[{n.min}, {n.max}], missing={n.missing}"
                )
            else:
                lines.append(f"  {col.name} (numeric): all values missing")
        elif col.categorical:
            c = col.categorical
            top = ", ".join(str(v["value"]) for v in c.top_values[:_MAX_TOP_VALUES])
            lines.append(
                f"  {col.name} (categorical): {c.unique} unique, top=[{top}], missing={c.missing}"
            )
        elif col.datetime:
            d = col.datetime
            lines.append(
                f"  {col.name} (datetime): {d.earliest} to {d.latest}, missing={d.missing}"
            )
    return "\n".join(lines) or "  (no columns)"


def _build_prompt(
    name: str,
    row_count: int | None,
    column_count: int | None,
    original_filename: str,
    quality: QualityResponse,
    statistics: StatisticsResponse,
) -> str:
    rows_label = f"{row_count:,}" if row_count is not None else "unknown"
    cols_label = str(column_count) if column_count is not None else "unknown"
    return "\n".join(
        [
            "You are a data analyst reviewing a dataset profile.",
            "",
            f'DATASET: "{name}" ({original_filename})',
            f"SHAPE: {rows_label} rows x {cols_label} columns",
            "",
            "DATA QUALITY:",
            _quality_text(quality),
            "",
            "COLUMN STATISTICS:",
            _stats_text(statistics),
            "",
            "Return a JSON object with exactly these four keys:",
            '- "summary": 2-3 sentence description of what this dataset likely represents.',
            '- "quality_summary": 1-2 sentence overall data quality assessment.',
            '- "key_findings": array of 3-5 notable statistical observations (strings).',
            '- "suggestions": array of 3-5 actionable data preparation suggestions (strings).',
        ]
    )


async def generate_dataset_insights(
    *,
    dataset_id: uuid.UUID,
    name: str,
    row_count: int | None,
    column_count: int | None,
    original_filename: str,
    quality: QualityResponse,
    statistics: StatisticsResponse,
    api_key: str,
    model: str,
) -> InsightResponse:
    client = anthropic.AsyncAnthropic(api_key=api_key)
    prompt = _build_prompt(
        name=name,
        row_count=row_count,
        column_count=column_count,
        original_filename=original_filename,
        quality=quality,
        statistics=statistics,
    )

    response = await client.messages.create(
        model=model,
        max_tokens=1024,
        thinking={"type": "disabled"},
        output_config={"effort": "low"},
        system=(
            "You are a data analyst. "
            "Respond only with a valid JSON object. No markdown code fences, no prose."
        ),
        messages=[{"role": "user", "content": prompt}],
    )

    text = next(
        (block.text for block in response.content if block.type == "text"),
        "{}",
    )
    data: dict[str, object] = json.loads(text)

    return InsightResponse(
        dataset_id=dataset_id,
        summary=str(data.get("summary", "")),
        quality_summary=str(data.get("quality_summary", "")),
        key_findings=_as_str_list(data.get("key_findings")),
        suggestions=_as_str_list(data.get("suggestions")),
        model_used=model,
    )


async def generate_report_title(
    *,
    dataset_name: str,
    column_names: list[str],
    api_key: str,
    model: str,
) -> str:
    """Generate a concise, descriptive report title from dataset metadata."""
    client = anthropic.AsyncAnthropic(api_key=api_key)
    cols = ", ".join(column_names[:15])
    prompt = "\n".join(
        [
            f'Dataset: "{dataset_name}"',
            f"Columns: {cols}",
            "",
            "Generate a concise, descriptive report title (5-10 words) for a data analysis report.",
            "Return only the title. No quotes. No explanation.",
        ]
    )
    response = await client.messages.create(
        model=model,
        max_tokens=64,
        thinking={"type": "disabled"},
        output_config={"effort": "low"},
        system="Respond with a report title only. Nothing else.",
        messages=[{"role": "user", "content": prompt}],
    )
    text = next(
        (block.text.strip() for block in response.content if block.type == "text"),
        f"Report: {dataset_name}",
    )
    return text.strip('"').strip("'").strip()


async def generate_column_labels(
    *,
    dataset_name: str,
    columns: list[tuple[str, str]],
    api_key: str,
    model: str,
) -> list[ColumnLabelSuggestion]:
    """Suggest human-friendly labels for each column based on name and inferred type."""
    client = anthropic.AsyncAnthropic(api_key=api_key)
    col_lines = "\n".join(f"  - {name} ({typ})" for name, typ in columns)
    prompt = "\n".join(
        [
            f'Dataset: "{dataset_name}"',
            "Columns:",
            col_lines,
            "",
            "For each column suggest a clear human-friendly label (2-5 words) and a one-sentence"
            " rationale.",
            "",
            "Return a JSON array. Each element must have exactly these keys:",
            '- "original_name": the exact original column name',
            '- "suggested_label": a clear human-readable label',
            '- "rationale": one sentence explaining the choice',
        ]
    )
    response = await client.messages.create(
        model=model,
        max_tokens=1024,
        thinking={"type": "disabled"},
        output_config={"effort": "low"},
        system=(
            "You are a data analyst. "
            "Respond only with a valid JSON array. No markdown code fences, no prose."
        ),
        messages=[{"role": "user", "content": prompt}],
    )
    text = next(
        (block.text for block in response.content if block.type == "text"),
        "[]",
    )
    raw: list[object] = json.loads(text)
    result: list[ColumnLabelSuggestion] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        d: dict[str, object] = item
        result.append(
            ColumnLabelSuggestion(
                original_name=str(d.get("original_name", "")),
                suggested_label=str(d.get("suggested_label", "")),
                rationale=str(d.get("rationale", "")),
            )
        )
    return result


def _as_str_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(x) for x in value]
    return []
