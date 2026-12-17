jobs = [
    {
        "job_name": "zimbabwe_mixed1",
        "task_overrides": [
            {"dur": 1},
            {"rand_seed": 421, "dur": 1},
            {}
        ]
    },
    {
        "job_name": "zimbabwe_mixed2",
        "task_overrides": [
            {"rand_seed": 422, "dur": 10},
        ]
    }

]


def generate_jobs():
    for job_spec in jobs:
        yield job_spec
