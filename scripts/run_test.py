import sys, os, json
from pathlib import Path

sys.path.insert(0, str(Path("ml-service").resolve()))
import app

client = app.app.test_client()

print("=" * 65)
print("  TEST SUITE: LifeScan AI Calibrated Prediction Engine")
print("=" * 65)

# Test 1: Service Health
h = client.get("/health")
print("\n[1] Health Check:")
print("Status Code:", h.status_code)
print("Data:", json.dumps(h.get_json(), indent=2))

test_cases = [
    (
        "Patient A (Healthy Young Adult)",
        {
            "Age": 32, "Sex": "F", "ChestPainType": "ATA", "RestingBP": 115, "Cholesterol": 175,
            "FastingBS": 0, "RestingECG": "Normal", "MaxHR": 172, "ExerciseAngina": "N", "Oldpeak": 0.0, "ST_Slope": "Up"
        }
    ),
    (
        "Patient B (Middle-Aged Moderate Profile)",
        {
            "Age": 54, "Sex": "M", "ChestPainType": "NAP", "RestingBP": 135, "Cholesterol": 230,
            "FastingBS": 0, "RestingECG": "Normal", "MaxHR": 140, "ExerciseAngina": "N", "Oldpeak": 0.8, "ST_Slope": "Flat"
        }
    ),
    (
        "Patient C (High Risk Senior with Cholesterol=0 missing)",
        {
            "Age": 66, "Sex": "M", "ChestPainType": "ASY", "RestingBP": 165, "Cholesterol": 0,
            "FastingBS": 1, "RestingECG": "ST", "MaxHR": 105, "ExerciseAngina": "Y", "Oldpeak": 3.5, "ST_Slope": "Flat"
        }
    ),
    (
        "Patient D (Severe Symptomatic Cardiac Case)",
        {
            "Age": 71, "Sex": "M", "ChestPainType": "ASY", "RestingBP": 175, "Cholesterol": 290,
            "FastingBS": 1, "RestingECG": "LVH", "MaxHR": 95, "ExerciseAngina": "Y", "Oldpeak": 4.5, "ST_Slope": "Down"
        }
    )
]

print("\n[2] Patient Prediction Tests:")
for title, payload in test_cases:
    res = client.post("/predict", json=payload)
    out = res.get_json()
    print(f"\n  --- {title} ---")
    print(f"  Key Inputs : Age {payload['Age']} | {payload['Sex']} | BP: {payload['RestingBP']} | Chol: {payload['Cholesterol']} | ST_Slope: {payload['ST_Slope']}")
    print(f"  Result     : {out}")
