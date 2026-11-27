import io, os, json, hashlib, warnings, sys
from pathlib import Path
import numpy as np
import pandas as pd
from xgboost import XGBClassifier
from sklearn.base import clone
from sklearn.model_selection import train_test_split, StratifiedKFold, RandomizedSearchCV
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier
from sklearn.svm import SVC
from sklearn.neural_network import MLPClassifier
from sklearn.calibration import CalibratedClassifierCV
from sklearn.metrics import (
    accuracy_score, precision_score, recall_score, f1_score, roc_auc_score,
    average_precision_score, brier_score_loss
)
import joblib

# Import custom transformer from ml-service module
sys.path.insert(0, str(Path("ml-service").resolve()))
from pipeline_components import ZeroPolicyTransformer

RANDOM_STATE = 42
N_ITER = 5
np.random.seed(RANDOM_STATE)

NUMERIC = ["Age", "RestingBP", "Cholesterol", "FastingBS", "MaxHR", "Oldpeak"]
CATEGORICAL = ["Sex", "ChestPainType", "RestingECG", "ExerciseAngina", "ST_Slope"]

def build_pipeline(model):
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
    return Pipeline([
        ("zero_policy", ZeroPolicyTransformer()),
        ("preprocess", prep),
        ("model", model)
    ])

def main():
    print("=" * 65)
    print("  LifeScan AI — Retraining with Reusable Pipeline Components")
    print("=" * 65)

    data_path = Path("heart.csv")
    df = pd.read_csv(data_path)
    X = df.drop(columns="HeartDisease").copy()
    y = df["HeartDisease"].astype(int).copy()

    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.20, stratify=y, random_state=RANDOM_STATE
    )

    model_spaces = {
        "Random Forest": (
            RandomForestClassifier(random_state=RANDOM_STATE, n_jobs=-1),
            {
                "model__n_estimators": [100, 200, 300],
                "model__max_depth": [None, 5, 8, 12],
                "model__min_samples_split": [2, 5, 10],
                "model__min_samples_leaf": [1, 2, 4],
                "model__max_features": ["sqrt", 0.7]
            }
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
                "model__learning_rate_init": [0.001, 0.005]
            }
        )
    }

    inner_cv = StratifiedKFold(n_splits=4, shuffle=True, random_state=RANDOM_STATE)
    results = []
    trained_pipelines = {}

    for model_name, (estimator, param_dist) in model_spaces.items():
        print(f"\nTuning {model_name}...")
        pipe = build_pipeline(estimator)
        search = RandomizedSearchCV(
            pipe, param_distributions=param_dist, n_iter=N_ITER,
            scoring="roc_auc", cv=inner_cv, refit=True,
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

        acc = accuracy_score(y_test, pred)
        prec = precision_score(y_test, pred, zero_division=0)
        rec = recall_score(y_test, pred, zero_division=0)
        f1 = f1_score(y_test, pred, zero_division=0)
        auc = roc_auc_score(y_test, prob)
        brier = brier_score_loss(y_test, prob)

        print(f"  {model_name} -> Test Acc: {acc*100:.2f}% | Recall: {rec*100:.2f}% | F1: {f1*100:.2f}% | ROC-AUC: {auc:.4f}")

        trained_pipelines[model_name] = calibrated
        results.append({
            "Model": model_name,
            "Accuracy": acc,
            "Precision": prec,
            "Recall": rec,
            "F1": f1,
            "ROC_AUC": auc,
            "Brier": brier,
            "Best_Params": search.best_params_
        })

    res_df = pd.DataFrame(results).sort_values(by=["ROC_AUC", "Recall"], ascending=False)
    best_name = res_df.iloc[0]["Model"]
    best_pipe = trained_pipelines[best_name]

    out_file = Path("ml-service/heart_disease_pipeline.pkl")
    joblib.dump(best_pipe, out_file)
    print(f"\nSaved winner '{best_name}' to {out_file}")

    meta = {
        "model_name": best_name,
        "metrics": {
            "accuracy": float(res_df.iloc[0]["Accuracy"]),
            "recall": float(res_df.iloc[0]["Recall"]),
            "precision": float(res_df.iloc[0]["Precision"]),
            "f1": float(res_df.iloc[0]["F1"]),
            "roc_auc": float(res_df.iloc[0]["ROC_AUC"]),
            "brier_score": float(res_df.iloc[0]["Brier"])
        },
        "best_params": {k: str(v) for k, v in res_df.iloc[0]["Best_Params"].items()}
    }
    with open("ml-service/model_metadata.json", "w") as f:
        json.dump(meta, f, indent=2)
    print("Metadata written.")

if __name__ == "__main__":
    main()
