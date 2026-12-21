"""Model observations remain valid JSON and identify any content removed for the budget."""

import json

MODEL_RESULT_CHARS = 8000


def model_result(tool: str, answer: dict, limit: int = MODEL_RESULT_CHARS) -> str:
    if limit < 256:
        raise ValueError("model observation limit must be at least 256 characters")
    encoded = json.dumps(answer, sort_keys=True)
    if len(encoded) <= limit:
        return encoded
    if tool == "read_file":
        # Never silently shorten a page then advertise the cursor after the lost lines.
        result = {k: answer[k] for k in ("service", "path", "read_path", "patch_path", "start_line") if k in answer}
        result.update(
            result="error",
            truncated=True,
            error="Source page exceeds the model observation budget; no partial page was delivered. "
            "Retry the same start_line with fewer max_lines.",
        )
        if len(json.dumps(result)) <= limit:
            return json.dumps(result, sort_keys=True)
        return json.dumps(
            {
                "result": "error",
                "truncated": True,
                "error": "Source page metadata exceeds the model observation budget; no partial page delivered.",
            }
        )
    result = json.loads(encoded)
    advice = {
        "query_logs": "Reduce lines or select a specific Pod/container.",
        "search_logs": "Narrow the expression/lookback or reduce limit.",
        "query_metrics": "Use a more focused expression and label filters.",
        "code_search": "Use a more specific literal query.",
        "list_source_files": "List a narrower service-relative directory.",
        "kubectl_list": "Use a label_selector or reduce limit.",
    }.get(tool, "Use supported inputs to request more focused evidence; no continuation cursor is supplied.")
    result.update(
        truncated=True,
        model_truncated=True,
        truncation_notice="Result shortened for the model. " + advice,
    )

    def candidates(obj: dict | list):
        found = []
        iterator = obj.items() if isinstance(obj, dict) else enumerate(obj)
        for key, value in iterator:
            if key in ("truncation_notice", "model_truncated", "truncated"):
                continue
            if isinstance(value, str) and len(value) > 200 or isinstance(value, list) and value:
                found.append((len(json.dumps(value)), obj, key, value))
            if isinstance(value, (dict, list)):
                found.extend(candidates(value))
        return found

    for _ in range(100):
        encoded = json.dumps(result, sort_keys=True)
        if len(encoded) <= limit:
            return encoded
        options = candidates(result)
        if not options:
            break
        _, parent, key, value = max(options, key=lambda item: item[0])
        parent[key] = (
            value[: len(value) // 2] if isinstance(value, list) else value[: len(value) // 2] + "...[truncated]"
        )
    # Pathological metadata (e.g. thousands of tiny fields): keep an explicit, valid summary.
    fallback = {
        "truncated": True,
        "model_truncated": True,
        "truncation_notice": "Response metadata exceeds the model budget. Narrow the query.",
        "preview": json.dumps(answer, sort_keys=True)[:1000],
    }
    if "result" in answer:
        fallback["result"] = str(answer["result"])[:40]
    if "error" in answer:
        fallback["error"] = str(answer["error"])[:500]
    while len(json.dumps(fallback)) > limit:
        key = max((k for k, v in fallback.items() if isinstance(v, str) and len(v) > 0), key=lambda k: len(fallback[k]))
        fallback[key] = fallback[key][: len(fallback[key]) // 2]
    return json.dumps(fallback, sort_keys=True)
