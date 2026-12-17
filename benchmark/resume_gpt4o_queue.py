"""Continuous-queue scheduler for the existing five-trial GPT-4o run.
Leaves original runner files and manifests intact. Uses the same patient client,
validated judge parser, request pacing, retry policy and atomic checkpoints.
Run alongside eval_reproduction.py, eval_gpt4o_five_trials.py,
resume_gpt4o_five_trials.py and resume_gpt4o_patient.py.
"""
import inspect
import textwrap

OLD = '''    # Limit the number of queued coroutines; on failure retain completed work.
    for i in range(0, len(pending), concurrency):
        results = await asyncio.gather(*(worker(j) for j in pending[i:i+concurrency]), return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors:
            raise RuntimeError(f'{label} stopped; successful checkpoints saved. First error: {errors[0]}') from errors[0]
'''
NEW = '''    # Each worker immediately takes the next job; the original pacer still
    # applies to every attempt, including retries. Do not dispatch new jobs
    # after a fatal error. Let already-started jobs finish and save.
    remaining = iter(pending)
    stop = asyncio.Event()
    errors = []

    async def pool_worker():
        while not stop.is_set():
            job = next(remaining, None)
            if job is None:
                return
            try:
                await worker(job)
            except Exception as error:
                errors.append(error)
                stop.set()
                return

    await asyncio.gather(*(pool_worker() for _ in range(min(concurrency, len(pending)))))
    if errors:
        raise RuntimeError(f'{label} stopped; successful checkpoints saved. First error: {errors[0]}') from errors[0]
'''


def install_queue(module):
    source = textwrap.dedent(inspect.getsource(module.stage))
    if source.count(OLD) != 1:
        raise RuntimeError('Unexpected base scheduler; refusing to patch. Original files are unchanged.')
    changed = source.replace(OLD, NEW, 1)
    namespace = {}
    exec(compile(changed, '<audited continuous queue scheduler>', 'exec'), module.__dict__, namespace)
    return namespace['stage']


def main():
    import eval_gpt4o_five_trials as runner
    import resume_gpt4o_patient as patient
    r = runner.r
    original = r.stage
    r.stage = install_queue(r)
    try:
        print('Continuous queue enabled; original request, pacing, retry and checkpoint logic retained.', flush=True)
        patient.main()
    finally:
        r.stage = original


if __name__ == '__main__':
    main()
