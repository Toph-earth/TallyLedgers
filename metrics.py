# metrics.py
import re
from typing import Any, Dict, List, Tuple

import pandas as pd

# Every spelling of "there is no id" that shows up in CSVs and DataFrames.
_NO_ID = {"", "NONE", "NAN", "NULL", "NA", "N/A", "<NA>", "NAT"}


def _is_none_id(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip().upper() in _NO_ID


def _norm_id(value: Any) -> str:
    """Canonical form used ONLY for comparison: '' means no id, otherwise stripped + upper-cased."""
    return "" if _is_none_id(value) else str(value).strip().upper()


def _display_id(value: Any) -> str:
    return "None" if _is_none_id(value) else str(value).strip()


class PerformanceMetricsEvaluator:
    @staticmethod
    def _find_key(dictionary: Dict[str, Any], aliases: List[str]) -> Any:
        """Finds value in a dictionary regardless of casing or spacing in keys."""
        norm_keys = {re.sub(r"[\s_]+", "", str(k).lower()): k for k in dictionary.keys()}
        for alias in aliases:
            norm_alias = re.sub(r"[\s_]+", "", alias.lower())
            if norm_alias in norm_keys:
                return dictionary[norm_keys[norm_alias]]
        return None

    @staticmethod
    def _has_key(dictionary: Dict[str, Any], aliases: List[str]) -> bool:
        norm_keys = {re.sub(r"[\s_]+", "", str(k).lower()) for k in dictionary.keys()}
        return any(re.sub(r"[\s_]+", "", a.lower()) in norm_keys for a in aliases)

    @staticmethod
    def evaluate(
        matches: List[Dict[str, Any]],
        ground_truth: List[Dict[str, Any]],
        start_time: float,
        end_time: float,
    ) -> Tuple[Dict[str, Any], pd.DataFrame]:

        execution_time = round(end_time - start_time, 4)
        df_eval = pd.DataFrame(matches)

        empty_summary = {
            "precision_pct": 0.0, "recall_pct": 0.0, "f1_score": 0.0, "fpr_pct": 0.0,
            "elapsed_seconds": execution_time, "scored": 0, "unlabelled": 0,
            "gt_rows_not_in_run": 0, "duplicate_gt_ids": 0,
            "tp": 0, "fp_spurious": 0, "wrong_match": 0, "fn_missed": 0, "tn": 0,
        }
        if df_eval.empty:
            return empty_summary, df_eval

        # 1. Locate the engine's chosen bank id.
        if "actual_bank_id" not in df_eval.columns:
            for key in ["matched_bank_id", "bank_statement_id", "utr", "bank_id", "matched_utr"]:
                if key in df_eval.columns:
                    df_eval["actual_bank_id"] = df_eval[key]
                    break
            else:
                df_eval["actual_bank_id"] = None

        has_gt = ground_truth is not None and len(ground_truth) > 0
        if not has_gt:
            df_eval["actual_bank_id"] = df_eval["actual_bank_id"].map(_display_id)
            cols = [c for c in ["transaction_id", "actual_bank_id", "match_tier",
                                "confidence_score", "reason"] if c in df_eval.columns]
            return empty_summary, df_eval[cols]

        # 2. Build the ground-truth map. A row WITHOUT an expected-id column is a
        #    schema problem, not "no match expected" — fail loudly instead of guessing.
        exp_aliases = ["expected_bank_id", "bank_statement_id", "bank_id", "expected_id", "utr"]
        if not PerformanceMetricsEvaluator._has_key(ground_truth[0], exp_aliases):
            raise ValueError(
                "Ground truth needs an 'expected_bank_id' column "
                "(leave it blank or write 'None' when no counterpart exists)."
            )

        gt_map: Dict[str, str] = {}
        duplicates = 0
        for item in ground_truth:
            tx_id = PerformanceMetricsEvaluator._find_key(item, ["transaction_id", "pg_id", "txn_id"])
            if _is_none_id(tx_id):
                continue
            key = str(tx_id).strip()
            exp = _norm_id(PerformanceMetricsEvaluator._find_key(item, exp_aliases))
            if key in gt_map:
                duplicates += 1
            gt_map[key] = exp

        run_ids = df_eval["transaction_id"].astype(str).str.strip()
        labelled = run_ids.isin(gt_map.keys())
        gt_rows_not_in_run = len(set(gt_map) - set(run_ids))

        # 3. Classify each labelled transaction. Unlabelled ones are NOT scored
        #    (previously they were silently treated as "no match expected").
        tp = fp_spurious = wrong = fn_missed = tn = 0
        statuses, expected_disp, actual_disp = [], [], []
        for tx, act_raw, is_lab in zip(run_ids, df_eval["actual_bank_id"], labelled):
            act = _norm_id(act_raw)
            actual_disp.append(_display_id(act_raw))
            if not is_lab:
                statuses.append("UNSCORED (no ground truth row)")
                expected_disp.append("-")
                continue
            exp = gt_map[tx]
            expected_disp.append(exp if exp else "None")
            if exp and act == exp:
                tp += 1; statuses.append("PASS (True Positive)")
            elif exp and not act:
                fn_missed += 1; statuses.append("FAIL (False Negative)")
            elif exp and act != exp:
                wrong += 1; statuses.append("FAIL (Wrong Match)")        # counts as FP *and* FN
            elif not exp and act:
                fp_spurious += 1; statuses.append("FAIL (False Positive)")
            else:
                tn += 1; statuses.append("PASS (True Negative)")

        df_eval["expected_bank_id"] = expected_disp
        df_eval["actual_bank_id"] = actual_disp
        df_eval["evaluation_status"] = statuses

        fp_total = fp_spurious + wrong
        fn_total = fn_missed + wrong
        precision = tp / (tp + fp_total) if (tp + fp_total) else 0.0
        recall = tp / (tp + fn_total) if (tp + fn_total) else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        fpr = fp_spurious / (fp_spurious + tn) if (fp_spurious + tn) else 0.0

        summary = {
            "precision_pct": round(precision * 100, 2),
            "recall_pct": round(recall * 100, 2),
            "f1_score": round(f1, 4),
            "fpr_pct": round(fpr * 100, 2),
            "elapsed_seconds": execution_time,
            "scored": int(labelled.sum()),
            "unlabelled": int((~labelled).sum()),
            "gt_rows_not_in_run": gt_rows_not_in_run,
            "duplicate_gt_ids": duplicates,
            "tp": tp, "fp_spurious": fp_spurious, "wrong_match": wrong,
            "fn_missed": fn_missed, "tn": tn,
        }

        display_cols = ["transaction_id", "expected_bank_id", "actual_bank_id",
                        "evaluation_status", "match_tier", "confidence_score", "reason"]
        return summary, df_eval[[c for c in display_cols if c in df_eval.columns]]
