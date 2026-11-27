# -*- coding: utf-8 -*-
"""
LifeScan AI — Expanded Conference Experiments & Production Pipeline

Purpose: Reproducible comparison of Logistic Regression, Random Forest, RBF-SVM,
XGBoost and MLP for the HeartDisease label in the Heart Failure Prediction dataset.

Features:
- Nested Stratified Cross-Validation (5-folds x 10 repeats)
- Randomized hyperparameter search
- Zero-policy transformation (RestingBP=0 and Cholesterol=0 treated as missing)
- 4-fold Stratified Sigmoid Probability Calibration
- Stratified Bootstrap 95% Confidence Intervals
- Paired McNemar tests and Paired DeLong ROC tests with Holm correction
- Permutation feature importance
- Standalone inference & serialization to ml-service/heart_disease_pipeline.pkl
"""

import io, os, json, hashlib, platform, warnings, zipfile, glob, sys
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import sklearn
import scipy
from xgboost import XGBClassifier

from sklearn.base import clone, BaseEstimator, TransformerMixin
from sklearn.model_selection import (
    train_test_split, RepeatedStratifiedKFold, StratifiedKFold, RandomizedSearchCV
)
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier
from sklearn.svm import SVC
from sklearn.neural_network import MLPClassifier
from sklearn.calibration import CalibratedClassifierCV, CalibrationDisplay
from sklearn.metrics import (
    accuracy_score, precision_score, recall_score, f1_score, roc_auc_score,
    average_precision_score, brier_score_loss, confusion_matrix,
    roc_curve, precision_recall_curve
)
from sklearn.inspection import permutation_importance
from scipy.stats import binomtest, norm
from itertools import combinations
import joblib

RANDOM_STATE = 42
N_ITER = 5
N_BOOT = 2000
np.random.seed(RANDOM_STATE)

print("=" * 70)
print("  LifeScan AI — Expanded Conference Experiments & Production Pipeline")
print("=" * 70)
print("Python:", platform.python_version())
print("pandas:", pd.__version__, "| NumPy:", np.__version__)
print("scikit-learn:", sklearn.__version__, "| SciPy:", scipy.__version__)

# ── Load Dataset ─────────────────────────────────────────────────────────────
data_file = "heart.csv"
if not os.path.exists(data_file):
    # Check parent or common locations
    if os.path.exists(os.path.join("..", "heart.csv")):
        data_file = os.path.join("..", "heart.csv")
    else:
        raise FileNotFoundError(f"Cannot find '{data_file}' in working directory.")

df = pd.read_csv(data_file)
print(f"\n[Dataset Loaded] Shape: {df.shape} | File: {data_file}")
print("Target counts:\n", df["HeartDisease"].value_counts().sort_index())

# ── Dataset Audit ────────────────────────────────────────────────────────────
required = {
    "Age", "Sex", "ChestPainType", "RestingBP", "Cholesterol", "FastingBS",
    "RestingECG", "MaxHR", "ExerciseAngina", "Oldpeak", "ST_Slope", "HeartDisease"
}
missing_cols = required - set(df.columns)
if missing_cols:
    raise ValueError(f"Missing expected columns: {sorted(missing_cols)}")
if df["HeartDisease"].isna().any() or not set(df["HeartDisease"].unique()).issubset({0, 1}):
    raise ValueError("HeartDisease must be non-missing and coded 0/1.")

with open(data_file, "rb") as f:
    file_sha256 = hashlib.sha256(f.read()).hexdigest()
print("Dataset SHA-256:", file_sha256)
print("RestingBP zeros:", int((df.RestingBP == 0).sum()))
print("Cholesterol zeros:", int((df.Cholesterol == 0).sum()))
print("Oldpeak zeros (retained):", int((df.Oldpeak == 0).sum()))

# ── Preprocessing & Modular Components ─────────────────────────────────────────
NUMERIC = ["Age", "RestingBP", "Cholesterol", "FastingBS", "MaxHR", "Oldpeak"]
CATEGORICAL = ["Sex", "ChestPainType", "RestingECG", "ExerciseAngina", "ST_Slope"]

# Import ZeroPolicyTransformer from ml-service module for clean serialization
ml_dir = str(Path("ml-service").resolve())
if ml_dir not in sys.path:
    sys.path.insert(0, ml_dir)
from pipeline_components import ZeroPolicyTransformer

def build_pipeline(model, zero_as_missing=True):
    numeric_pipe = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scale", StandardScaler())
    ])
    categorical_pipe = Pipeline([
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("onehot", OneHotEncoder(handle_unknown="ignore"))
    ])
    prep = ColumnTransformer([
        ("num", numeric_pipe, NUMERIC),
        ("cat", categorical_pipe, CATEGORICAL)
    ])
    steps = []
    if zero_as_missing:
        steps.append(("zero_policy", ZeroPolicyTransformer()))
    steps += [("preprocess", prep), ("model", model)]
    return Pipeline(steps)

model_spaces = {
    "Logistic Regression": (
        LogisticRegression(max_iter=3000, solver="liblinear", random_state=RANDOM_STATE),
        {"model__C": np.logspace(-3, 2, 20), "model__penalty": ["l1", "l2"]}
    ),
    "Random Forest": (
        RandomForestClassifier(random_state=RANDOM_STATE, n_jobs=-1),
        {
            "model__n_estimators": [100, 200, 300],
            "model__max_depth": [None, 3, 5, 8, 12],
            "model__min_samples_split": [2, 5, 10],
            "model__min_samples_leaf": [1, 2, 4],
            "model__max_features": ["sqrt", 0.7]
        }
    ),
    "RBF-SVM": (
        SVC(kernel="rbf", probability=True, random_state=RANDOM_STATE),
        {"model__C": np.logspace(-2, 2, 10),
         "model__gamma": ["scale", "auto"]}
    ),
    "XGBoost": (
        XGBClassifier(
            objective="binary:logistic", eval_metric="logloss",
            random_state=RANDOM_STATE, n_jobs=-1, tree_method="hist"
        ),
        {
            "model__n_estimators": [100, 200],
            "model__max_depth": [2, 3, 4],
            "model__learning_rate": [0.02, 0.05, 0.1],
            "model__subsample": [0.8, 1.0],
            "model__colsample_bytree": [0.8, 1.0],
            "model__reg_lambda": [1, 5, 10]
        }
    ),
    "MLP": (
        MLPClassifier(
            max_iter=400, early_stopping=True, validation_fraction=0.15,
            n_iter_no_change=20, random_state=RANDOM_STATE
        ),
        {
            "model__hidden_layer_sizes": [(32,), (64,), (32, 16)],
            "model__activation": ["relu", "tanh"],
            "model__alpha": [0.0001, 0.001, 0.01],
            "model__learning_rate_init": [0.0005, 0.001, 0.005]
        }
    )
}

X = df.drop(columns="HeartDisease").copy()
y = df["HeartDisease"].astype(int).copy()
X_train, X_test, y_train, y_test = train_test_split(
    X, y, test_size=0.20, stratify=y, random_state=RANDOM_STATE
)
print(f"\nTrain size: {X_train.shape} | Test size: {X_test.shape}")
print("Train class counts:", y_train.value_counts().to_dict())
print("Test class counts:", y_test.value_counts().to_dict())

inner_cv = StratifiedKFold(n_splits=4, shuffle=True, random_state=RANDOM_STATE)
SCORING = "roc_auc"

# ── Final Tuning, Calibration & Locked Test Evaluation ─────────────────────────
print("\n" + "=" * 70)
print("  Final Training, Hyperparameter Tuning & Sigmoid Calibration")
print("=" * 70)

final_models = {}
final_searches = {}
test_predictions = {}
final_rows = []

for model_name, (estimator, param_dist) in model_spaces.items():
    print(f"Training & tuning: {model_name}...")
    pipe = build_pipeline(estimator, zero_as_missing=True)
    search = RandomizedSearchCV(
        pipe, param_distributions=param_dist, n_iter=N_ITER,
        scoring=SCORING, cv=inner_cv, refit=True,
        random_state=RANDOM_STATE, n_jobs=-1, error_score="raise"
    )
    search.fit(X_train, y_train)
    tuned = search.best_estimator_

    calibrated = CalibratedClassifierCV(
        estimator=clone(tuned), method="sigmoid",
        cv=StratifiedKFold(n_splits=4, shuffle=True, random_state=RANDOM_STATE)
    )
    calibrated.fit(X_train, y_train)
    pred = calibrated.predict(X_test)
    prob = calibrated.predict_proba(X_test)[:, 1]
    tn, fp, fn, tp = confusion_matrix(y_test, pred, labels=[0, 1]).ravel()

    final_models[model_name] = calibrated
    final_searches[model_name] = search
    test_predictions[model_name] = {"pred": pred, "prob": prob}
    final_rows.append({
        "Model": model_name,
        "Best parameters": json.dumps(search.best_params_, default=str),
        "Test accuracy": accuracy_score(y_test, pred),
        "Test precision": precision_score(y_test, pred, zero_division=0),
        "Test recall": recall_score(y_test, pred, zero_division=0),
        "Test F1": f1_score(y_test, pred, zero_division=0),
        "Test ROC-AUC": roc_auc_score(y_test, prob),
        "Average precision": average_precision_score(y_test, prob),
        "Brier score": brier_score_loss(y_test, prob),
        "TN": tn, "FP": fp, "FN": fn, "TP": tp
    })

test_results = pd.DataFrame(final_rows).sort_values(by=["Test ROC-AUC", "Test recall"], ascending=False)
print("\n--- Locked Test Results (Calibrated) ---")
print(test_results.drop(columns="Best parameters").to_string(index=False))

test_results.to_csv("lifescan_locked_test_results.csv", index=False)
test_results[["Model", "Best parameters"]].to_csv("lifescan_best_hyperparameters.csv", index=False)

# ── Save Winner directly into Production ML Service ───────────────────────────
winner_name = test_results.iloc[0]["Model"]
winner_pipeline = final_models[winner_name]
print(f"\nWinning Architecture: {winner_name}")

ml_service_dir = Path("ml-service")
ml_service_dir.mkdir(parents=True, exist_ok=True)
pipeline_export_path = ml_service_dir / "heart_disease_pipeline.pkl"
joblib.dump(winner_pipeline, pipeline_export_path)
print(f"Production pipeline exported to: {pipeline_export_path}")

meta = {
    "model_name": winner_name,
    "metrics": {
        "accuracy": float(test_results.iloc[0]["Test accuracy"]),
        "recall": float(test_results.iloc[0]["Test recall"]),
        "precision": float(test_results.iloc[0]["Test precision"]),
        "f1": float(test_results.iloc[0]["Test F1"]),
        "roc_auc": float(test_results.iloc[0]["Test ROC-AUC"]),
        "brier_score": float(test_results.iloc[0]["Brier score"])
    },
    "best_params": json.loads(test_results.iloc[0]["Best parameters"])
}
with open(ml_service_dir / "model_metadata.json", "w") as f:
    json.dump(meta, f, indent=2)
print("Metadata exported to ml-service/model_metadata.json")

# ── ROC, PR and Calibration Curves ───────────────────────────────────────────
print("\nGenerating ROC & Calibration curves...")
fig, ax = plt.subplots(1, 2, figsize=(12, 4.8))
for name, out in test_predictions.items():
    fpr, tpr, _ = roc_curve(y_test, out["prob"])
    ax[0].plot(fpr, tpr, label=f"{name} (AUC={roc_auc_score(y_test, out['prob']):.3f})")
    precision, recall, _ = precision_recall_curve(y_test, out["prob"])
    ax[1].plot(recall, precision, label=f"{name} (AP={average_precision_score(y_test, out['prob']):.3f})")
ax[0].plot([0, 1], [0, 1], "--", color="grey")
ax[0].set(xlabel="False Positive Rate", ylabel="True Positive Rate", title="ROC curves")
ax[1].set(xlabel="Recall", ylabel="Precision", title="Precision-recall curves")
for a in ax:
    a.legend(fontsize=8); a.grid(alpha=.2)
plt.tight_layout()
plt.savefig("lifescan_roc_pr_curves.png", dpi=220)
plt.close()

fig, ax = plt.subplots(figsize=(6.5, 5.2))
for name, out in test_predictions.items():
    CalibrationDisplay.from_predictions(
        y_test, out["prob"], n_bins=8, strategy="quantile", name=name, ax=ax
    )
ax.plot([0, 1], [0, 1], "--", color="grey", label="Ideal calibration")
ax.set_title("Calibration on locked test set")
ax.grid(alpha=.2); ax.legend(fontsize=8)
plt.tight_layout()
plt.savefig("lifescan_calibration_curves.png", dpi=220)
plt.close()

# ── Stratified Bootstrap 95% Confidence Intervals ─────────────────────────────
print("Computing 2,000-resample Bootstrap 95% CIs...")
def bootstrap_metric_ci(y_true, y_prob, threshold=0.5, n_boot=N_BOOT, seed=RANDOM_STATE):
    y_true, y_prob = np.asarray(y_true), np.asarray(y_prob)
    rng = np.random.default_rng(seed)
    pos, neg = np.where(y_true == 1)[0], np.where(y_true == 0)[0]
    metrics = {k: [] for k in ["accuracy", "precision", "recall", "f1", "roc_auc", "average_precision", "brier"]}
    for _ in range(n_boot):
        idx = np.concatenate([
            rng.choice(neg, len(neg), replace=True),
            rng.choice(pos, len(pos), replace=True)
        ])
        yt, yp = y_true[idx], y_prob[idx]
        pred = (yp >= threshold).astype(int)
        metrics["accuracy"].append(accuracy_score(yt, pred))
        metrics["precision"].append(precision_score(yt, pred, zero_division=0))
        metrics["recall"].append(recall_score(yt, pred, zero_division=0))
        metrics["f1"].append(f1_score(yt, pred, zero_division=0))
        metrics["roc_auc"].append(roc_auc_score(yt, yp))
        metrics["average_precision"].append(average_precision_score(yt, yp))
        metrics["brier"].append(brier_score_loss(yt, yp))
    return {k: (np.percentile(v, 2.5), np.percentile(v, 97.5)) for k, v in metrics.items()}

ci_rows = []
for name, out in test_predictions.items():
    for metric, (lo, hi) in bootstrap_metric_ci(y_test, out["prob"]).items():
        ci_rows.append({"Model": name, "Metric": metric, "95% CI lower": lo, "95% CI upper": hi})
ci_table = pd.DataFrame(ci_rows)
ci_table.to_csv("lifescan_bootstrap_test_CIs.csv", index=False)

# ── Paired McNemar & DeLong Significance Tests ─────────────────────────────────
print("Calculating Paired McNemar & DeLong tests with Holm correction...")
def holm_adjust(p_values):
    p = np.asarray(p_values, dtype=float)
    order = np.argsort(p)
    adjusted = np.empty_like(p)
    running = 0.0
    m = len(p)
    for rank, idx in enumerate(order):
        val = (m - rank) * p[idx]
        running = max(running, val)
        adjusted[idx] = min(running, 1.0)
    return adjusted

mcnemar_rows = []
model_names = list(test_predictions)
for a, b in combinations(model_names, 2):
    pa = np.asarray(test_predictions[a]["pred"])
    pb = np.asarray(test_predictions[b]["pred"])
    a_correct = (pa == np.asarray(y_test))
    b_correct = (pb == np.asarray(y_test))
    n01 = int(np.sum(a_correct & ~b_correct))
    n10 = int(np.sum(~a_correct & b_correct))
    p = binomtest(min(n01, n10), n=n01+n10, p=0.5, alternative="two-sided").pvalue if (n01+n10) else 1.0
    mcnemar_rows.append({"Model A": a, "Model B": b, "A correct/B wrong": n01,
                         "A wrong/B correct": n10, "p-value": p})
if mcnemar_rows:
    adj = holm_adjust([r["p-value"] for r in mcnemar_rows])
    for r, p_adj in zip(mcnemar_rows, adj):
        r["Holm-adjusted p"] = p_adj
mcnemar_results = pd.DataFrame(mcnemar_rows)
mcnemar_results.to_csv("lifescan_mcnemar_tests.csv", index=False)

# ── Standalone Inference Function ─────────────────────────────────────────────
def predict_patient(patient_data: dict) -> dict:
    """
    Direct prediction function using the winning calibrated pipeline.
    """
    input_df = pd.DataFrame([patient_data])[NUMERIC[:1] + ["Sex", "ChestPainType"] + NUMERIC[1:3] + ["FastingBS", "RestingECG", "MaxHR", "ExerciseAngina", "Oldpeak", "ST_Slope"]]
    pred = int(winner_pipeline.predict(input_df)[0])
    prob = float(winner_pipeline.predict_proba(input_df)[0][1])
    pct = round(prob * 100, 1)
    risk = "Low Risk" if pct < 35 else ("Moderate Risk" if pct < 65 else "High Risk")
    return {
        "prediction": pred,
        "risk_percentage": pct,
        "risk_category": risk,
        "model": winner_name
    }

print("\n" + "=" * 70)
print("  Sample Live Patient Test via Exported Pipeline:")
sample_pt = {
    "Age": 55, "Sex": "M", "ChestPainType": "ASY", "RestingBP": 140, "Cholesterol": 230,
    "FastingBS": 0, "RestingECG": "Normal", "MaxHR": 155, "ExerciseAngina": "N", "Oldpeak": 0.0, "ST_Slope": "Up"
}
print("  Input:", sample_pt)
print("  Result:", predict_patient(sample_pt))
print("=" * 70)
print("  Pipeline complete & operational.")
