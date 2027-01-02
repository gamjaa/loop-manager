"""Node stage adapter. Only advertise stages backed by an installed executor."""
import platform

from loop_manager_internal.execution.validation_feedback import redact_secrets


def capabilities(settings):
    def values(key,default):
        return settings.values.get('node',key,fallback=default).replace(',',' ').split()
    return dict(os=platform.system().lower(),tools=values('tools',''),slots=settings.max_ai,
                providers=values('providers','codex claude'),
                roles=values('roles','worker reviewer verify archive') if execute else [])


# Stage implementations are connected in 2-2. Do not claim work without an executor.
execute = None


def invoke(executor,task,state,root,settings,authorized):
    try:
        return executor(task,state,root,settings,authorized)
    except Exception as exc:
        return dict(outcome='blocked',evidence=redact_secrets(str(exc)) or type(exc).__name__)
