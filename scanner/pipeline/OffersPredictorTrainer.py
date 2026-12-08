import os
from datetime import datetime
from typing import cast

import mlflow
import mlflow.sklearn
import numpy as np
import pandas as pd
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from mlflow import MlflowClient
from pipeline.PipelineTemplate import PipelineTemplate
from sklearn.compose import ColumnTransformer, TransformedTargetRegressor
from sklearn.ensemble import (
    AdaBoostRegressor,
    ExtraTreesRegressor,
    GradientBoostingRegressor,
    HistGradientBoostingRegressor,
    RandomForestRegressor,
)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import BayesianRidge, ElasticNet, HuberRegressor, Lasso, Ridge
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.model_selection import train_test_split
from sklearn.neighbors import KNeighborsRegressor
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler
from sklearn.svm import SVR
from xgboost import XGBRegressor


def parse_bool_to_float(
    df: pd.DataFrame,
    other: bool = False,
) -> pd.DataFrame:
    mapping = {
        "t": 1.0, "true": 1.0, "1": 1.0, "1.0": 1.0,
        "f": 0.0, "false": 0.0, "0": 0.0, "0.0": 0.0,
    }

    def convert_col(col: pd.Series) -> pd.Series:
        normalized = col.dropna().astype(str).str.strip().str.lower()
        mapped = normalized.map(mapping)
        return mapped.reindex(col.index).fillna(float(other)).astype(float)

    return df.apply(convert_col)


class OffersPredictorTrainer(PipelineTemplate):
    TABLE = "offers"
    EXPERIMENT_NAME = "offers-training"
    MODEL_NAME = "market-value-model"
    MLFLOW_URL = os.getenv("MLFLOW_TRACKING_URI", "http://localhost:5000")

    def __init__(self, db):
        self.db = db
        self.mlflow_url = os.getenv("MLFLOW_TRACKING_URI", self.MLFLOW_URL)
        self.all_offers = []
        self.run_ids: list[str] = []
        self.model_uris: dict[str, str] = {}
        self.run_date: str | None = None

        self.cat_cols = [
            "city",
            "type",
            "building_type",
            "building_material",
            "kitchen_type",
            "parking",
            "condition",
            "heating",
        ]
        self.num_cols = [
            "area",
            "rooms",
            "bed_rooms",
            "bathrooms",
            "floor",
            "building_floors",
            "build_year",
            "balcony_area",
            "rent_fee",
            "school_dist",
            "kindergarten_dist",
            "university_dist",
            "shop_dist",
            "public_transport_dist",
            "park_dist",
            "medical_dist",
            "pharmacy_dist",
            "city_center_dist",
        ]
        self.bool_cols = [
            "lift",
            "has_balcony",
            "storage_room",
            "accessible",
            "fenced",
            "monitoring",
            "school",
            "kindergarten",
            "university",
            "shop",
            "public_transport",
            "park",
            "medical",
            "pharmacy",
            "city_center",
        ]

        self.models = [
            ("HistGradientBoostingRegressor", HistGradientBoostingRegressor(random_state=42)),
            (
                "HistGradientBoostingRegressor (absolute_error)",
                HistGradientBoostingRegressor(loss="absolute_error", random_state=42),
            ),
            ("LGBMRegressor", LGBMRegressor(random_state=42, verbose=-1)),
            ("XGBRegressor", XGBRegressor(random_state=42, n_estimators=300, learning_rate=0.05)),
            ("CatBoostRegressor", CatBoostRegressor(random_state=42, verbose=0)),
            ("RandomForestRegressor", RandomForestRegressor(n_estimators=200, random_state=42, n_jobs=-1)),
            ("ExtraTreesRegressor", ExtraTreesRegressor(n_estimators=200, random_state=42, n_jobs=-1)),
            ("GradientBoostingRegressor", GradientBoostingRegressor(random_state=42)),
            (
                "GradientBoostingRegressor (huber)",
                GradientBoostingRegressor(loss="huber", random_state=42),
            ),
            ("AdaBoostRegressor", AdaBoostRegressor(random_state=42)),
            ("Ridge", Ridge(alpha=1.0)),
            ("Lasso", Lasso(alpha=0.01, max_iter=5000)),
            ("ElasticNet", ElasticNet(alpha=0.01, l1_ratio=0.5, max_iter=5000)),
            ("HuberRegressor", HuberRegressor(max_iter=1000)),
            ("BayesianRidge", BayesianRidge()),
            ("KNeighborsRegressor", KNeighborsRegressor(n_neighbors=10, weights="distance", n_jobs=-1)),
            ("SVR", SVR(C=10.0, kernel="rbf")),
            (
                "MLPRegressor",
                MLPRegressor(
                    hidden_layer_sizes=(128, 64),
                    max_iter=500,
                    early_stopping=True,
                    random_state=42,
                ),
            ),
        ]

    def extract(self):
        self.all_offers = self.db.get_all_data(self.TABLE)

    def create_pipeline(self, model_instance):
        num_pipe = make_pipeline(
            FunctionTransformer(pd.DataFrame.astype, kw_args={"dtype": float}),
            SimpleImputer(strategy="median"),
            StandardScaler(),
        )

        cat_pipe = make_pipeline(
            FunctionTransformer(
                pd.DataFrame.mask,
                kw_args={"cond": pd.isna, "other": float("nan")},
            ),
            OneHotEncoder(handle_unknown="ignore", sparse_output=False),
        )

        bool_pipe = FunctionTransformer(
            parse_bool_to_float,
            kw_args={"other": False},
        )

        return Pipeline([
            (
                "preprocessor",
                ColumnTransformer([
                    ("num", num_pipe, self.num_cols),
                    ("cat", cat_pipe, self.cat_cols),
                    ("bool", bool_pipe, self.bool_cols),
                ]),
            ),
            (
                "model",
                TransformedTargetRegressor(
                    regressor=model_instance,
                    func=np.log1p,
                    inverse_func=np.expm1,
                ),
            ),
        ])

    def transform(self):
        self.run_ids = []
        self.model_uris = {}
        self.run_date = datetime.now().strftime("%Y-%m-%d")

        if not self.all_offers:
            print("No offers fetched from database; skipping training.")
            return

        df = pd.DataFrame(self.all_offers)
        if "price" not in df.columns:
            print("Missing 'price' column in offers data; skipping training.")
            return

        df = df.dropna(subset=["price"])
        df = df[df["price"] > 0]
        if len(df) < 2:
            print("Not enough valid offers to train; skipping training.")
            return

        feature_cols = self.cat_cols + self.num_cols + self.bool_cols
        X = df[feature_cols]
        y = df["price"]

        X_train, X_test, y_train, y_test = train_test_split(
            X,
            y,
            test_size=0.2,
            random_state=42,
        )

        mlflow.set_tracking_uri(self.mlflow_url)
        mlflow.set_experiment(self.EXPERIMENT_NAME)

        for run_name, model in self.models:
            pipeline = self.create_pipeline(model)
            print("Fitting model:", run_name)
            try:
                with mlflow.start_run(run_name=run_name) as run:
                    mlflow.set_tag("date", self.run_date)
                    print("Artifact URI:", run.info.artifact_uri)
                    pipeline.fit(X_train, y_train)
                    y_pred = pipeline.predict(X_test)

                    if not np.isfinite(y_pred).all():
                        raise ValueError("Model produced non-finite predictions")

                    metrics: dict[str, float] = {
                        "r2": cast(float, r2_score(y_test, y_pred)),
                        "mae": cast(float, mean_absolute_error(y_test, y_pred)),
                        "rmse": cast(float, root_mean_squared_error(y_test, y_pred)),
                    }

                    mlflow.log_metrics(metrics)
                    mlflow.log_param("model_type", model.__class__.__name__)
                    mlflow.log_params(model.get_params())
                    model_info = mlflow.sklearn.log_model(
                        sk_model=pipeline,
                        name="model",
                        serialization_format="cloudpickle",
                    )
                    self.run_ids.append(run.info.run_id)
                    self.model_uris[run.info.run_id] = model_info.model_uri
            except Exception as exc:
                print(f"Failed to train/log model '{run_name}': {exc}")

    def load(self):
        mlflow.set_tracking_uri(self.mlflow_url)
        client = MlflowClient(tracking_uri=self.mlflow_url)


        experiment = mlflow.get_experiment_by_name(self.EXPERIMENT_NAME)
        if experiment is None:
            print(f"MLflow experiment '{self.EXPERIMENT_NAME}' not found; skipping registration.")
            return

        run_date = self.run_date or datetime.now().strftime("%Y-%m-%d")
        runs = mlflow.search_runs(
            experiment_ids=[experiment.experiment_id],
            filter_string=f"attributes.status = 'FINISHED' AND tags.date = '{run_date}'",
            order_by=["metrics.r2 DESC"],
            max_results=1,
        )
        if self.run_ids:
            runs = runs[runs["run_id"].isin(self.run_ids)]

        if runs.empty:
            print("No finished runs found to register.")
            return

        best_run_id = runs.iloc[0]["run_id"]
        model_uri = self.model_uris.get(best_run_id, f"runs:/{best_run_id}/model")
        registered_model = mlflow.register_model(model_uri=model_uri, name=self.MODEL_NAME)

        client.set_registered_model_alias(
            name=self.MODEL_NAME,
            alias="production",
            version=registered_model.version,
        )