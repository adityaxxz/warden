import json
import logging

from warden.observability.logging import JobIdFilter, JsonFormatter, bind_job_id


def _render(msg: str, **extra: object) -> dict[str, object]:
    record = logging.LogRecord("warden.test", logging.INFO, __file__, 1, msg, None, None)
    for k, v in extra.items():
        setattr(record, k, v)
    JobIdFilter().filter(record)
    return json.loads(JsonFormatter().format(record))


def test_line_is_json_with_null_job_id_outside_a_job() -> None:
    out = _render("hello")
    assert out["msg"] == "hello"
    assert out["level"] == "INFO"
    assert out["job_id"] is None


def test_bound_job_id_appears_on_every_line() -> None:
    with bind_job_id("job-123"):
        assert _render("a")["job_id"] == "job-123"
        assert _render("b")["job_id"] == "job-123"
    assert _render("c")["job_id"] is None


def test_extra_fields_are_included() -> None:
    out = _render("step", step="step_one")
    assert out["step"] == "step_one"
