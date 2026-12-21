DISPATCHERS = [
    {
        "dispatcher_id": "dispatcher-USWS-01",
        "region": "us-east",
        "state_weights": {
            "TERMINAL": 0.03,
            "INITIAL": 0.05,
            "TRANSLATING": 0.10,
            "COMPLETED": 0.82,
        },
    },
    {
        "dispatcher_id": "dispatcher-USES-02",
        "region": "us-west",
        "state_weights": {
            "TERMINAL": 0.02,
            "INITIAL": 0.04,
            "TRANSLATING": 0.08,
            "COMPLETED": 0.86,
        },
    },
    {
        "dispatcher_id": "dispatcher-EUWS-03",
        "region": "europe-west",
        "state_weights": {
            "TERMINAL": 0.04,
            "INITIAL": 0.05,
            "TRANSLATING": 0.12,
            "COMPLETED": 0.79,
        },
    },
    {
        "dispatcher_id": "dispatcher-EUES-04",
        "region": "europe-north",
        "state_weights": {
            "TERMINAL": 0.02,
            "INITIAL": 0.03,
            "TRANSLATING": 0.07,
            "COMPLETED": 0.88,
        },
    },
    {
        "dispatcher_id": "dispatcher-ASSS-05",
        "region": "asia-south",
        "state_weights": {
            "TERMINAL": 0.03,
            "INITIAL": 0.26,
            "TRANSLATING": 0.16,
            "COMPLETED": 0.55,
        },
    },
    {
        "dispatcher_id": "dispatcher-ASNS-06",
        "region": "asia-north",
        "state_weights": {
            "TERMINAL": 0.03,
            "INITIAL": 0.04,
            "TRANSLATING": 0.09,
            "COMPLETED": 0.84,
        },
    },
    {
        "dispatcher_id": "dispatcher-ASES-07",
        "region": "asia-east",
        "state_weights": {
            "TERMINAL": 0.02,
            "INITIAL": 0.03,
            "TRANSLATING": 0.08,
            "COMPLETED": 0.87,
        },
    },
    {
        "dispatcher_id": "dispatcher-ASWS-08",
        "region": "asia-west",
        "state_weights": {
            "TERMINAL": 0.35,
            "INITIAL": 0.05,
            "TRANSLATING": 0.15,
            "COMPLETED": 0.45,
        },
    },
    {
        "dispatcher_id": "dispatcher-BRWS-09",
        "region": "brazil-west",
        "state_weights": {
            "TERMINAL": 0.04,
            "INITIAL": 0.05,
            "TRANSLATING": 0.11,
            "COMPLETED": 0.80,
        },
    },
    {
        "dispatcher_id": "dispatcher-BRES-10",
        "region": "brazil-east",
        "state_weights": {
            "TERMINAL": 0.03,
            "INITIAL": 0.04,
            "TRANSLATING": 0.10,
            "COMPLETED": 0.83,
        },
    },
]

REGIONS = [
    "us-east",
    "us-west",
    "europe-west",
    "europe-north",
    "asia-south",
    "asia-east",
    "asia-west",
    "asia-north",
    "brazil-west",
    "brazil-east",
]

PRODUCT_LINES = [
    "Food Preparation",
    "Food Preservation",
    "Air Care",
    "Small Appliances",
    "Modularization",
    "Electronics",
]
