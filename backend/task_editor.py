"""Personal question editor: field whitelist, reference-answer check and student preview.

The editor reuses ``import_bank.validate_task`` and ``bank`` grading so that the preview, the
answer check and the saved question are interpreted exactly like imported and live questions.
"""

import copy

import bank
from import_bank import validate_task

# Fields owned by the server. A client cannot choose them.
SERVER_FIELDS = {"id", "section", "block", "setName", "version", "archived", "correctAnswer"}
# Kept from the stored question when the editor payload omits them (figures and time limits
# come from imports and are not editable in the form).
PRESERVED = ("figure", "timeLimit", "topic")
COMMON = {"type", "title", "prompt", "level", "hint", *PRESERVED}
FIELDS = {
    "choice": {"options", "answer"},
    "graph": {
        "nodes",
        "requiredEdges",
        "weighted",
        "refEdges",
        "graphKind",
        "graphArg",
        "example",
    },
    "order": {"nodes", "edges", "start", "mode"},
    "sort": {"array", "algo", "steps"},
    "blank": {"template", "blanks"},
}
MAX_TASKS_PER_SET = 500


def clean(payload, stored=None):
    """Return a candidate question from editor input; raise ValueError on unknown fields."""
    if not isinstance(payload, dict):
        raise ValueError("Each question must be an object.")
    kind = payload.get("type")
    if kind not in FIELDS:
        raise ValueError("Unknown question type.")
    allowed = COMMON | FIELDS[kind]
    unknown = sorted(k for k in payload if k not in allowed and k not in SERVER_FIELDS)
    if unknown:
        raise ValueError("Unsupported field: " + ", ".join(unknown) + ".")
    task = {}
    for key in PRESERVED:
        if stored and key in stored:
            task[key] = copy.deepcopy(stored[key])
    for key, value in payload.items():
        if key in allowed and value is not None:
            task[key] = copy.deepcopy(value)
    if kind == "graph" and not task.get("weighted"):
        task.pop("weighted", None)
        task.pop("refEdges", None)
    return task


def reference_payload(task):
    """A student answer built from the answer key, in the shape ``bank.run_check`` reads."""
    kind = task["type"]
    if kind == "choice":
        return {"choice": task["answer"]}
    if kind == "graph":
        if task.get("weighted") and task.get("refEdges"):
            return {"edges": bank._kruskal(task["refEdges"], task["nodes"])}
        if task.get("requiredEdges") is not None:
            return {"edges": task["requiredEdges"]}
        return {"edges": task.get("example")}
    if kind == "order":
        return {
            "order": bank.sample_order(task["nodes"], task["edges"], task["start"], task["mode"])
        }
    if kind == "sort":
        return {"array": task["expected"]}
    return {"blanks": [b["answer"] for b in task["blanks"]]}


def check(task):
    """Validate a candidate question and verify that its answer key is accepted.

    Returns the normalised question. Raises ValueError with a message for the teacher.
    """
    task = copy.deepcopy(task)
    task.setdefault("id", "preview")
    validate_task(task)
    if (
        task["type"] == "graph"
        and not task.get("weighted")
        and "requiredEdges" not in task
        and "example" not in task
    ):
        raise ValueError(
            "Add an example graph that satisfies the property so the answer can be checked."
        )
    if task["type"] == "graph" and task.get("weighted") and not task.get("refEdges"):
        raise ValueError("Provide the weighted edges of the reference graph.")
    if not bank.run_check(task, reference_payload(task)):
        raise ValueError("The reference answer is not accepted by the grader. Fix the answer key.")
    return task


def preview(task):
    """Student view plus teacher answer for the dry-run endpoint."""
    task = check(task)
    return {
        "student": bank.public_task(task),
        "answer": bank.answer_text(task),
        "reference": "accepted",
        "task": task,
    }
