#!/usr/bin/python
"""
Model Server for Two-Tower Inference
Handles model loading and serving
"""

import os
import sys
import logging
import numpy as np # Added for tensor type and NaN simulation
from typing import List, Dict, Tuple

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.two_tower import TwoTowerModel
from models.feature_store import FeatureStore
from models.vector_store import VectorStore

from openfeature.contrib.provider.flagd import FlagdProvider
from opentelemetry import trace

# Setup logger - use 'main' to integrate with OpenTelemetry logging handler
logger = logging.getLogger('main')

class ModelServer:
    """
    Serves two-tower model for online inference.
    """
    
    def __init__(
        self,
        model_path: str = None,
        feature_cache_dir: str = "./feature_cache",
        vector_cache_path: str = "./vector_cache/vectors.pkl",
        use_random_weights: bool = True
    ):
        """
        Initialize model server.
        
        Args:
            model_path: Path to model weights
            feature_cache_dir: Directory for feature cache
            vector_cache_path: Path to vector cache
            use_random_weights: Use random weights for MVP
        """
        print("🚀 Initializing Model Server...")
        
        # Initialize components
        self.model = TwoTowerModel(
            model_path=model_path,
            use_random_weights=use_random_weights
        )
        
        self.feature_store = FeatureStore(cache_dir=feature_cache_dir)
        self.vector_store = VectorStore(
            embedding_dim=self.model.embedding_dim,
            cache_path=vector_cache_path
        )
        
        print("✓ Model Server initialized successfully")
    
    def initialize_catalog(self, product_ids: List[str]):
        """
        Initialize product catalog with embeddings.
        
        Args:
            product_ids: List of product IDs
        """
        print(f"📦 Initializing catalog with {len(product_ids)} products...")
        
        # Initialize features
        self.feature_store.initialize_item_catalog(
            product_ids,
            feature_dim=self.model.item_feature_dim
        )
        
        # Generate and store item embeddings
        item_features = self.feature_store.batch_get_item_features(product_ids)
        item_embeddings = self.model.encode_items_batch(item_features)
        
        self.vector_store.add_items_batch(product_ids, item_embeddings)
        self.vector_store.save_cache()
        
        stats = self.vector_store.get_stats()
        print(f"✓ Catalog initialized: {stats['num_items']} items, {stats['memory_mb']:.2f} MB")
    
    def get_recommendations(
        self,
        user_id: str,
        excluded_product_ids: List[str] = None,
        top_k: int = 5,
        api = None
    ) -> List[str]:
        """
        Get personalized recommendations.
        
        Args:
            user_id: User identifier
            excluded_product_ids: Products to exclude (e.g., already in cart)
            top_k: Number of recommendations
            
        Returns:
            List of recommended product IDs
        """

        # Get current span for tracing
        span = trace.get_current_span()
        client = api.get_client() if api else None

        # ---------------------------------------------------------
        # Fault 5: User Query Payload Issue (Security/OOM)
        # ---------------------------------------------------------
        # User query payload too long
        if client and client.get_boolean_value("RecommendationUserQueryPayloadError", False):
            span.set_attribute("app.recommendation.payload_attack", True)
            # Simulate a payload that is too large, causing OOM or buffer issues
            # In a real scenario, this might be a malicious 10MB string
            large_payload = "A" * (10**8) # ~100MB string allocation to trigger memory spikes
            user_id = user_id + large_payload
        else:
            span.set_attribute("app.recommendation.payload_attack", False)

        if len(user_id) > 100: logger.warning("User ID is suspiciously large, potential payload attack detected.")
        
        # Get user features and embedding
        user_features = self.feature_store.get_user_features(user_id)
        user_embedding = self.model.encode_user(user_features)
        
        # DEBUG: Check embedding data type and shape
        logger.info(f"DEBUG: user_embedding dtype: {user_embedding.dtype}")
        logger.info(f"DEBUG: user_embedding shape: {user_embedding.shape}")

        # ---------------------------------------------------------
        # Fault 3: Pre-computation results are NaN
        # ---------------------------------------------------------
        # All results in prev program is NaN，leads to vector all NaN
        if client and client.get_boolean_value("RecommendationNaNPropagationError", False):
            span.set_attribute("app.recommendation.nan_propagation", True)
            # Corrupt the embedding with Not a Number (NaN)
            # This will cause dot products to result in NaN later
            user_embedding[:] = []
        else:
            span.set_attribute("app.recommendation.nan_propagation", False)



        # ---------------------------------------------------------
        # Fault 1: Vector Dimension Mismatch (User Tower vs Item Tower)
        # ---------------------------------------------------------
        # User Tower and Item Tower/Vector DB Vector Dimension Mismatch
        embedding_dimension_mis_match_error = client.get_boolean_value("RecommendationEmbeddingDimensionMismatch", False)
        
        if embedding_dimension_mis_match_error:
            span.set_attribute("app.recommendation.dimension_mismatch_enabled", True)
            user_embedding = user_embedding[:-10]  # Introduce dimension mismatch error
        else:
            span.set_attribute("app.recommendation.dimension_mismatch_enabled", False)


        # ---------------------------------------------------------
        # Fault 2: Tensor Type Mismatch
        # ---------------------------------------------------------
        # Tensor type mismatch, like model embedding is float16，but VDB or gRPC is float32
        if client and client.get_boolean_value("RecommendationTensorTypeMismatchError", False):
            span.set_attribute("app.recommendation.type_mismatch", True)
            # Force cast to float16. If downstream logic (like FAISS or gRPC) 
            # strictly requires float64, this triggers a Type Error or serialization failure
            user_embedding = user_embedding.astype(str)
            
            # assert user_embedding.dtype == np.float64, f"user_embedding dtype mismatch: {user_embedding.dtype} != float64"
        else:
            span.set_attribute("app.recommendation.type_mismatch", False)
        

        # Search for similar items
        results = self.vector_store.search(
            query_embedding=user_embedding,
            top_k=top_k,
            excluded_ids=excluded_product_ids
        )
        
        # Extract product IDs
        recommended_ids = [item_id for item_id, score in results]


        # ---------------------------------------------------------
        # Fault 4: DB Synchronization Lag
        # ---------------------------------------------------------
        # DB syncronization lag, Rec sys recommended a ID，but ID does not exist in Product Catelog
        if client and client.get_boolean_value("RecommendationDBSyncLagError", False):
            span.set_attribute("app.recommendation.db_sync_lag", True)
            # Inject a "Ghost" ID that exists in the vector index (hypothetically) 
            # but has been deleted from the SQL database/Product Catalog.
            # This causes 404s in the frontend.
            recommended_ids.insert(0, "product_id_ghost_99999")
        else:
            span.set_attribute("app.recommendation.db_sync_lag", False)

        return recommended_ids
    
    def get_recommendations_with_scores(
        self,
        user_id: str,
        excluded_product_ids: List[str] = None,
        top_k: int = 5
    ) -> List[Tuple[str, float]]:
        """
        Get personalized recommendations with scores.
        
        Args:
            user_id: User identifier
            excluded_product_ids: Products to exclude
            top_k: Number of recommendations
            
        Returns:
            List of (product_id, score) tuples
        """
        # Get user features and embedding
        user_features = self.feature_store.get_user_features(user_id)
        user_embedding = self.model.encode_user(user_features)
        
        # Search for similar items
        results = self.vector_store.search(
            query_embedding=user_embedding,
            top_k=top_k,
            excluded_ids=excluded_product_ids
        )
        
        return results
    
    def update_item_embedding(self, item_id: str):
        """
        Update embedding for a single item.
        
        Args:
            item_id: Item identifier
        """
        item_features = self.feature_store.get_item_features(item_id)
        item_embedding = self.model.encode_item(item_features)
        self.vector_store.add_item(item_id, item_embedding)
    
    def get_server_stats(self) -> Dict:
        """Get server statistics"""
        return {
            'model': {
                'embedding_dim': self.model.embedding_dim,
                'user_feature_dim': self.model.user_feature_dim,
                'item_feature_dim': self.model.item_feature_dim
            },
            'feature_store': {
                'num_users': len(self.feature_store.user_features),
                'num_items': len(self.feature_store.item_features)
            },
            'vector_store': self.vector_store.get_stats()
        }