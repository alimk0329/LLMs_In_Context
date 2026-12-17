"""Resume the unchanged five-trial runner with the existing audited alias.
Only the API client timeout is changed (180 -> 300 seconds).
All checkpoint paths, prompts, providers and manifest checks are preserved.
"""
import eval_gpt4o_five_trials as runner
import resume_gpt4o_five_trials as resume


def main():
    original_client = runner.r.AsyncOpenAI

    def patient_client(*args, **kwargs):
        kwargs['timeout'] = 300.0
        return original_client(*args, **kwargs)

    runner.r.AsyncOpenAI = patient_client
    try:
        print('API timeout: 300 seconds; existing audited identifier correction retained.', flush=True)
        resume.main()
    finally:
        runner.r.AsyncOpenAI = original_client


if __name__ == '__main__':
    main()
