import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin

class ZeroPolicyTransformer(BaseEstimator, TransformerMixin):
    """
    Transforms zero values in RestingBP and Cholesterol to NaN
    so the subsequent SimpleImputer can replace them with median values.
    """
    def fit(self, X, y=None):
        return self

    def transform(self, X):
        X = pd.DataFrame(X).copy()
        for col in ["RestingBP", "Cholesterol"]:
            if col in X.columns:
                X.loc[X[col] == 0, col] = np.nan
        return X
