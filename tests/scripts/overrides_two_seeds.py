def generate_jobs():
    for seed in (100, 101):
        yield {"job_name": f"seed_{seed}", "task_overrides": [{"rand_seed": seed}]}
