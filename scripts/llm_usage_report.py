"""Read Gemini usage without calling an LLM; explicitly import a billing baseline."""

import argparse
import json
from datetime import datetime

from services.llm.usage_ledger import GeminiUsageLedger


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--baseline-key")
    parser.add_argument("--baseline-units", type=int)
    parser.add_argument("--baseline-observed-at", type=datetime.fromisoformat)
    arguments = parser.parse_args()
    baseline = (arguments.baseline_key, arguments.baseline_units, arguments.baseline_observed_at)
    if any(value is not None for value in baseline) and not all(value is not None for value in baseline):
        parser.error("All three --baseline-* options are required together")
    if not 1 <= arguments.days <= 3650:
        parser.error("--days must be between 1 and 3650")
    store = GeminiUsageLedger.from_env()
    if arguments.baseline_key is not None:
        store.import_search_baseline(*baseline)
    print(json.dumps({
        "search_budget": store.snapshot(),
        "daily_usage_utc": store.daily_report(arguments.days),
    }, ensure_ascii=True, indent=2, default=str))


if __name__ == "__main__":
    main()