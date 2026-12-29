"""Durable input acknowledgements. Acknowledgement does not verify business state."""
from .journal import Journal
from .settings import settings


class ReplayCheckpoint:
    def __init__(self, state, record, steps, serial, instance):
        self.store = Journal(settings.workdir / ".studio")
        context = Journal.enrich(self.store.root, {"session": state})["session"]
        if context.get("device_id") and context["device_id"] != serial:
            raise ValueError("session bound to a different device")
        if context.get("process_instance_id") and context["process_instance_id"] != instance:
            raise ValueError("session bound to a different instance")
        self.binding = (context.get("project_id") or state["package"], serial, state["package"], instance)
        self.artifact = record["artifact_id"]
        descriptions = [dict(effect=s["action"] != "assert", input_summary=s["action"],
                             expected="UI input acknowledgement or assertion and after snapshot",
                             artifact_id=self.artifact, session_id=state["session_id"],
                             counter=s.get("counter")) for s in steps]
        self.task = self.store.task(*self.binding, "create", payload={"steps": descriptions})
        record.update(task_id=self.task["task_id"], project_id=self.binding[0], serial=serial,
                      process_instance_id=instance)

    def update(self, action, **kw):
        self.task = self.store.task(*self.binding, action, self.task["task_id"],
                                    dict(revision=self.task["revision"], **kw))

    def begin(self, serial, instance):
        if (serial, instance) != (self.binding[1], self.binding[3]):
            raise ValueError("replay target changed")
        self.update("begin", confirmed=True)

    def finish(self, receipt):
        ok = receipt.get("ok") is True
        attempted = receipt["input_attempted"]
        if ok and receipt.get("business_result_verified"):
            self.update("finish", receipt=dict(ok=True, verified=True, scope="visible counter",
                        observed_counter=receipt["observed_counter"], artifact_id=self.artifact,
                        after_sha256=receipt["after_sha256"], business_result_verified=True))
            return
        if not attempted and self.task["steps"][self.task["cursor"]].get("counter"):
            self.update("resolve", confirmed=True, applied=False, evidence_ref=self.artifact)
            return
        self.update("finish", receipt=dict(ok=ok, verified=ok or not attempted,
                    no_effect=not ok and not attempted, effect_unknown=attempted and not ok,
                    artifact_id=self.artifact, scope="UI acknowledgement only",
                    business_result_verified=False))
