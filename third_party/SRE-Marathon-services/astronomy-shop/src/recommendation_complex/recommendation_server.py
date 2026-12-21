"""
Recommendation Service Server with Two-Tower Model.

This is the updated main server file that integrates:
- Two-tower model for embeddings
- Feature store for real-time features
- Vector database for candidate retrieval
- Ranking service for personalization
- Online data collection
- Comprehensive logging and metrics
"""
# Python
import os
import random
import time
import signal
import sys
from concurrent import futures
from typing import List, Optional, Dict, Any

# Pip
import grpc
from opentelemetry import trace, metrics
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from openfeature import api
from openfeature.contrib.provider.flagd import FlagdProvider
from openfeature.contrib.hook.opentelemetry import TracingHook
import numpy as np

# Local
import logging
import demo_pb2
import demo_pb2_grpc

from grpc_health.v1 import health_pb2
from grpc_health.v1 import health_pb2_grpc

from logger import (
    setup_logger,
    ComponentLogger,
    RequestLogger,
    set_correlation_id,
    server_logger
)
from metrics import init_metrics, MetricsCollector, compute_diversity_score

# Two-tower recommender imports
from config import config, SystemConfig
from schemas import (
    UserFeatures,
    ItemFeatures,
    UserInteraction,
    InteractionType,
    RecommendationRequest,
    RecommendationResponse
)
from two_tower_model import TwoTowerModelManager
from feature_store import FeatureStore
from vector_db import VectorDatabase
from data_collector import DataCollector
from ranking_service import RankingService

# Initialize main logger
logger = setup_logger('recommendation')
engine_logger = ComponentLogger('engine')


class TwoTowerRecommendationEngine:
    """
    Main recommendation engine using the two-tower architecture.
    """
    
    def __init__(
        self,
        model_path: Optional[str] = None,
        use_frozen_random_model: bool = True,
        metrics_collector: Optional[MetricsCollector] = None
    ):
        """
        Initialize the recommendation engine.
        
        Args:
            model_path: Path to trained model (optional)
            use_frozen_random_model: If True, use a randomly initialized frozen model
            metrics_collector: Metrics collector for recording metrics
        """
        self.metrics = metrics_collector
        start_time = time.perf_counter()
        
        engine_logger.info(
            "Initializing Two-Tower Recommendation Engine",
            model_path=model_path,
            use_frozen_model=use_frozen_random_model
        )
        
        try:
            # Initialize components with individual error handling
            self.feature_store = self._init_feature_store()
            self.vector_db = self._init_vector_db()
            self.data_collector = self._init_data_collector()
            self.model_manager = self._init_model(model_path, use_frozen_random_model)
            self.ranking_service = self._init_ranking_service()
            
            # Bootstrap with synthetic data if needed
            self._bootstrap_if_needed()
            
            # Start background services
            self.feature_store.start()
            self.data_collector.start()
            
            init_time = (time.perf_counter() - start_time) * 1000
            engine_logger.info(
                "Two-Tower Recommendation Engine initialized successfully",
                initialization_time_ms=round(init_time, 2),
                feature_store_healthy=self.feature_store.health_check(),
                vector_db_healthy=self.vector_db.health_check()
            )
            
        except Exception as e:
            engine_logger.critical(
                "Failed to initialize Two-Tower Recommendation Engine",
                error_type=type(e).__name__,
                error=str(e)
            )
            raise
    
    def _init_feature_store(self) -> FeatureStore:
        """Initialize feature store with error handling."""
        try:
            store = FeatureStore()
            engine_logger.info("Feature store initialized")
            return store
        except Exception as e:
            engine_logger.error(
                "Feature store initialization failed",
                error=str(e)
            )
            raise
    
    def _init_vector_db(self) -> VectorDatabase:
        """Initialize vector database with error handling."""
        try:
            db = VectorDatabase()
            engine_logger.info("Vector database initialized")
            return db
        except Exception as e:
            engine_logger.error(
                "Vector database initialization failed",
                error=str(e)
            )
            raise
    
    def _init_data_collector(self) -> DataCollector:
        """Initialize data collector with error handling."""
        try:
            collector = DataCollector()
            engine_logger.info("Data collector initialized")
            return collector
        except Exception as e:
            engine_logger.error(
                "Data collector initialization failed",
                error=str(e)
            )
            raise
    
    def _init_model(self, model_path: Optional[str], use_frozen: bool) -> TwoTowerModelManager:
        """Initialize model manager with error handling."""
        try:
            if use_frozen:
                manager = self._initialize_frozen_random_model()
            else:
                manager = TwoTowerModelManager(model_path=model_path)
            engine_logger.info(
                "Model initialized",
                frozen=use_frozen,
                model_path=model_path
            )
            return manager
        except Exception as e:
            engine_logger.error(
                "Model initialization failed",
                error=str(e)
            )
            raise
    
    def _init_ranking_service(self) -> RankingService:
        """Initialize ranking service."""
        try:
            service = RankingService(self.model_manager, self.feature_store)
            engine_logger.info("Ranking service initialized")
            return service
        except Exception as e:
            engine_logger.error(
                "Ranking service initialization failed",
                error=str(e)
            )
            raise
    
    def _initialize_frozen_random_model(self) -> TwoTowerModelManager:
        """Initialize a frozen randomly initialized model for online serving."""
        engine_logger.info("Initializing frozen random model")
        
        try:
            import torch
                        
            manager = TwoTowerModelManager(device='cpu', use_numpy_only=config.model.use_numpy_only)
            engine_logger.info("TwoTowerModelManager created")
            
            if hasattr(manager, 'model') and manager.model is not None:
                # Freeze all weights
                for param in manager.model.parameters():
                    param.requires_grad = False
                manager.model.eval()
            
            engine_logger.info("Model weights frozen and set to eval mode")
            
            # Initialize ID mappings with synthetic data
            synthetic_gen = self.data_collector.synthetic_generator
            engine_logger.info("Synthetic generator accessed for ID mappings")           
            manager.user_id_mapping = {
                uid: i for i, uid in enumerate(synthetic_gen.users.keys())
            }
            manager.item_id_mapping = {
                iid: i for i, iid in enumerate(synthetic_gen.items.keys())
            }
            engine_logger.info("User and item ID mappings initialized")
            categories = set()
            brands = set()
            for item in synthetic_gen.items.values():
                categories.add(item.category)
                brands.add(item.brand)
            
            engine_logger.info("Categories and brands collected")
            
            manager.category_mapping = {cat: i for i, cat in enumerate(sorted(categories))}
            manager.brand_mapping = {brand: i for i, brand in enumerate(sorted(brands))}
            
            engine_logger.info(
                "Frozen random model initialized",
                num_users=len(manager.user_id_mapping),
                num_items=len(manager.item_id_mapping),
                num_categories=len(manager.category_mapping),
                num_brands=len(manager.brand_mapping)
            )
            
            return manager
            
        except Exception as e:
            engine_logger.error(
                "Failed to initialize frozen model",
                error_type=type(e).__name__,
                error=str(e)
            )
            raise
    
    def _bootstrap_if_needed(self):
        """Bootstrap the system with synthetic data if needed."""
        engine_logger.info("Checking if bootstrap is needed")
        
        try:
            # Generate synthetic interactions
            interactions, samples = self.data_collector.bootstrap_with_synthetic_data(
                num_interactions=50000
            )
            
            engine_logger.info(
                "Synthetic data generated",
                num_interactions=len(interactions),
                num_samples=len(samples)
            )
            
            # Index item embeddings
            self._index_all_items()
            
            # Initialize popular items in feature store
            self._initialize_popular_items()
            
            # Store user and item features
            self._store_features()
            
            engine_logger.info("Bootstrap complete")
            
        except Exception as e:
            engine_logger.error(
                "Bootstrap failed",
                error_type=type(e).__name__,
                error=str(e)
            )
            raise
    
    def _index_all_items(self):
        """Index all item embeddings in the vector database."""
        items = self.data_collector.get_synthetic_items()
        
        engine_logger.info(
            "Starting item indexing",
            total_items=len(items)
        )
        
        start_time = time.perf_counter()
        
        item_ids = list(items.keys())
        item_features = list(items.values())
        
        # Compute embeddings in batches
        batch_size = 500
        all_embeddings = []
        all_metadata = []
        
        for i in range(0, len(item_ids), batch_size):
            batch_start = time.perf_counter()
            batch_features = item_features[i:i + batch_size]
            batch_ids = item_ids[i:i + batch_size]
            
            try:
                embeddings = self.model_manager.get_item_embeddings_batch(batch_features)
                all_embeddings.append(embeddings)
                
                for f in batch_features:
                    all_metadata.append({
                        'category': f.category,
                        'price': f.price,
                        'popularity_score': f.total_views + f.total_purchases * 10
                    })
                
                batch_time = (time.perf_counter() - batch_start) * 1000
                engine_logger.debug(
                    f"Indexed batch {i // batch_size + 1}",
                    batch_size=len(batch_features),
                    items_processed=min(i + batch_size, len(item_ids)),
                    total_items=len(item_ids),
                    batch_latency_ms=round(batch_time, 2)
                )
                
            except Exception as e:
                engine_logger.error(
                    "Failed to compute embeddings for batch",
                    batch_start=i,
                    batch_size=batch_size,
                    error=str(e)
                )
                raise
        
        # Concatenate and index
        try:
            all_embeddings = np.vstack(all_embeddings)
            self.vector_db.index_items(item_ids, all_embeddings, all_metadata)
            
            # Also store in feature store
            for item_id, embedding in zip(item_ids, all_embeddings):
                self.feature_store.set_item_embedding(item_id, embedding.tolist())
            
            total_time = (time.perf_counter() - start_time) * 1000
            engine_logger.info(
                "Item indexing complete",
                total_items=len(item_ids),
                embedding_dim=all_embeddings.shape[1],
                total_latency_ms=round(total_time, 2)
            )
            
        except Exception as e:
            engine_logger.error(
                "Failed to index items in vector database",
                error_type=type(e).__name__,
                error=str(e)
            )
            raise
    
    def _initialize_popular_items(self):
        """Initialize popular items in the feature store."""
        items = self.data_collector.get_synthetic_items()
        
        engine_logger.info(
            "Initializing popular items",
            total_items=len(items)
        )
        
        for item_id, item in items.items():
            popularity_score = item.total_views + item.total_purchases * 10
            self.feature_store.update_popular_items(
                item_id,
                item.category,
                popularity_score
            )
        
        engine_logger.info("Popular items initialized")
    
    def _store_features(self):
        """Store user and item features in the feature store."""
        users = self.data_collector.get_synthetic_users()
        items = self.data_collector.get_synthetic_items()
        
        engine_logger.info(
            "Storing features in feature store",
            num_users=len(users),
            num_items=len(items)
        )
        
        start_time = time.perf_counter()
        
        for user_id, user_feat in users.items():
            self.feature_store.set_user_features(user_feat)
        
        for item_id, item_feat in items.items():
            self.feature_store.set_item_features(item_feat)
        
        total_time = (time.perf_counter() - start_time) * 1000
        engine_logger.info(
            "Features stored successfully",
            num_users=len(users),
            num_items=len(items),
            latency_ms=round(total_time, 2)
        )
    
    def get_recommendations(
        self,
        user_id: str,
        context_item_ids: List[str] = None,
        exclude_item_ids: List[str] = None,
        num_recommendations: int = 5,
        category_filter: Optional[str] = None,
        diversity_factor: float = 0.3
    ) -> RecommendationResponse:
        """
        Get personalized recommendations for a user.
        
        Args:
            user_id: User ID
            context_item_ids: Items the user is currently viewing
            exclude_item_ids: Items to exclude from recommendations
            num_recommendations: Number of recommendations to return
            category_filter: Optional category filter
            diversity_factor: Diversity factor for re-ranking (0-1)
        
        Returns:
            RecommendationResponse with recommended items
        """
        # Create request logger for this recommendation request
        req_logger = RequestLogger(user_id=user_id)
        
        start_time = time.perf_counter()
        context_item_ids = context_item_ids or []
        exclude_item_ids = exclude_item_ids or []
        
        # Create request
        request = RecommendationRequest(
            user_id=user_id,
            context_item_ids=context_item_ids,
            exclude_item_ids=exclude_item_ids,
            num_recommendations=num_recommendations,
            category_filter=category_filter,
            diversity_factor=diversity_factor
        )
        
        try:
            # Stage 1: Get or create user features
            feature_start = time.perf_counter()
            user_features = self.feature_store.get_user_features(user_id)
            is_cold_start = user_features is None
            
            if is_cold_start:
                user_features = UserFeatures(user_id=user_id)
                self.feature_store.set_user_features(user_features)
                
                req_logger.log_stage(
                    "user_features",
                    cold_start=True,
                    latency_ms=round((time.perf_counter() - feature_start) * 1000, 2)
                )
                
                if self.metrics:
                    self.metrics.increment('app_cold_start_users')
            else:
                req_logger.log_stage(
                    "user_features",
                    cold_start=False,
                    total_purchases=user_features.total_purchases,
                    total_views=user_features.total_views,
                    latency_ms=round((time.perf_counter() - feature_start) * 1000, 2)
                )
            
            # Stage 2: Compute user embedding
            embedding_start = time.perf_counter()
            user_embedding = self.model_manager.get_user_embedding(user_features)
            embedding_time = (time.perf_counter() - embedding_start) * 1000
            
            req_logger.log_stage(
                "user_embedding",
                embedding_dim=len(user_embedding),
                latency_ms=round(embedding_time, 2)
            )
            
            if self.metrics:
                self.metrics.record('app_model_inference_latency', embedding_time)
                self.metrics.increment('app_user_embeddings_computed')
            
            # Store embedding for caching
            self.feature_store.set_user_embedding(user_id, user_embedding.tolist())
            
            # Stage 3: Retrieve candidates from vector DB
            retrieval_start = time.perf_counter()
            candidate_ids, candidate_scores = self.vector_db.retrieve_candidates(
                user_embedding,
                top_k=config.vector_db.top_k_candidates,
                category_filter=category_filter,
                exclude_ids=exclude_item_ids + context_item_ids
            )
            retrieval_time = (time.perf_counter() - retrieval_start) * 1000
            
            req_logger.log_stage(
                "candidate_retrieval",
                candidates_retrieved=len(candidate_ids),
                category_filter=category_filter,
                latency_ms=round(retrieval_time, 2)
            )
            
            if self.metrics:
                self.metrics.record('app_vector_search_latency', retrieval_time)
                self.metrics.record('app_candidates_retrieved', len(candidate_ids))
            
            # Check if we got candidates
            if not candidate_ids:
                req_logger.log_fallback(
                    reason="no_candidates_retrieved",
                    category_filter=category_filter
                )
                
                if self.metrics:
                    self.metrics.increment('app_fallback_counter')
                
                return self.ranking_service.get_popular_fallback(request)
            
            # Stage 4: Rank candidates
            ranking_start = time.perf_counter()
            response = self.ranking_service.rank(
                request,
                user_embedding,
                candidate_ids,
                candidate_scores
            )
            ranking_time = (time.perf_counter() - ranking_start) * 1000
            
            req_logger.log_stage(
                "ranking",
                candidates_ranked=len(candidate_ids),
                recommendations_returned=len(response.recommended_items),
                latency_ms=round(ranking_time, 2)
            )
            
            if self.metrics:
                self.metrics.record('app_ranking_latency', ranking_time)
            
            # Compute diversity score
            if response.recommended_items:
                item_features = self.feature_store.get_item_features_batch(
                    response.recommended_items
                )
                categories = [f.category for f in item_features.values() if f]
                brands = [f.brand for f in item_features.values() if f]
                diversity = compute_diversity_score(categories, brands)
                
                if self.metrics:
                    self.metrics.record('app_diversity_score', diversity)
                
                response.explanation = {
                    'diversity_score': round(diversity, 3),
                    'unique_categories': len(set(categories)),
                    'unique_brands': len(set(brands))
                }
            
            # Update latency
            total_time = (time.perf_counter() - start_time) * 1000
            response.latency_ms = total_time
            
            # Log completion
            req_logger.log_complete(
                recommendations=len(response.recommended_items),
                source=response.retrieval_source,
                diversity_score=response.explanation.get('diversity_score') if response.explanation else None
            )
            
            if self.metrics:
                self.metrics.record('app_recommendations_latency', total_time)
                self.metrics.increment(
                    'app_two_tower_recommendations',
                    len(response.recommended_items),
                    {'source': 'two_tower'}
                )
            
            return response
            
        except Exception as e:
            req_logger.log_error(e, stage="unknown")
            
            if self.metrics:
                self.metrics.record_error('recommendation_engine', type(e).__name__)
                self.metrics.increment('app_fallback_counter')
            
            engine_logger.error(
                "Error generating recommendations, using fallback",
                user_id=user_id,
                error_type=type(e).__name__,
                error=str(e)
            )
            
            # Fallback to popular items
            return self.ranking_service.get_popular_fallback(request)
    
    def record_interaction(
        self,
        user_id: str,
        item_id: str,
        interaction_type: InteractionType,
        **kwargs
    ):
        """Record a user interaction for online learning."""
        engine_logger.debug(
            "Recording interaction",
            user_id=user_id,
            item_id=item_id,
            interaction_type=interaction_type.value
        )
        
        try:
            interaction = UserInteraction(
                user_id=user_id,
                item_id=item_id,
                interaction_type=interaction_type,
                **kwargs
            )
            
            # Update feature store
            self.feature_store.update_user_features_from_interaction(user_id, interaction)
            self.feature_store.update_item_features_from_interaction(item_id, interaction)
            
            # Record for training data
            self.data_collector.record_interaction(interaction)
            
            if self.metrics:
                self.metrics.increment(
                    'app_interactions_recorded',
                    1,
                    {'type': interaction_type.value}
                )
            
        except Exception as e:
            engine_logger.error(
                "Failed to record interaction",
                user_id=user_id,
                item_id=item_id,
                error=str(e)
            )
    
    def health_check(self) -> Dict[str, Any]:
        """Perform health check on all components."""
        health = {
            'healthy': True,
            'components': {}
        }
        
        # Check feature store
        fs_healthy = self.feature_store.health_check()
        health['components']['feature_store'] = {
            'healthy': fs_healthy,
            'stats': self.feature_store.get_stats()
        }
        if not fs_healthy:
            health['healthy'] = False
        
        # Check vector database
        vdb_healthy = self.vector_db.health_check()
        health['components']['vector_db'] = {
            'healthy': vdb_healthy,
            'stats': self.vector_db.get_stats()
        }
        if not vdb_healthy:
            health['healthy'] = False
        
        # Check model
        model_healthy = self.model_manager is not None
        health['components']['model'] = {
            'healthy': model_healthy,
            'type': 'numpy' if config.model.use_numpy_only else 'pytorch'
        }
        
        engine_logger.info(
            "Health check completed",
            overall_healthy=health['healthy'],
            components={k: v['healthy'] for k, v in health['components'].items()}
        )
        
        return health
    
    def shutdown(self):
        """Shutdown the engine gracefully."""
        engine_logger.info("Shutting down recommendation engine")
        
        try:
            self.feature_store.stop()
            engine_logger.info("Feature store stopped")
        except Exception as e:
            engine_logger.error("Error stopping feature store", error=str(e))
        
        try:
            self.data_collector.stop()
            engine_logger.info("Data collector stopped")
        except Exception as e:
            engine_logger.error("Error stopping data collector", error=str(e))
        
        engine_logger.info("Recommendation engine shutdown complete")


# Global engine instance
recommendation_engine: Optional[TwoTowerRecommendationEngine] = None
metrics_collector: Optional[MetricsCollector] = None

# Legacy cache for fallback
cached_ids = []
first_run = True


class RecommendationService(demo_pb2_grpc.RecommendationServiceServicer):
    """gRPC service for recommendations."""
    
    def ListRecommendations(self, request, context):
        global recommendation_engine, metrics_collector
        
        # Generate correlation ID for request tracing
        correlation_id = set_correlation_id()
        
        span = trace.get_current_span()
        span.set_attribute("correlation_id", correlation_id)
        
        server_logger.info(
            "Received ListRecommendations request",
            correlation_id=correlation_id,
            product_ids_count=len(request.product_ids)
        )
        
        start_time = time.perf_counter()
        
        # Parse request
        request_product_ids_str = ''.join(request.product_ids)
        request_product_ids = request_product_ids_str.split(',') if request_product_ids_str else []
        
        server_logger.debug(
            "Parsed request",
            correlation_id=correlation_id,
            context_items=request_product_ids
        )
        
        # Use two-tower engine if available
        if recommendation_engine is not None:
            try:
                # Get user ID from context or generate one
                user_id = getattr(request, 'user_id', None) or f"USER_{hash(str(request_product_ids)) % 10000:08d}"
                
                server_logger.debug(
                    "Using two-tower engine",
                    correlation_id=correlation_id,
                    user_id=user_id
                )
                
                # Get recommendations
                rec_response = recommendation_engine.get_recommendations(
                    user_id=user_id,
                    context_item_ids=request_product_ids,
                    exclude_item_ids=request_product_ids,
                    num_recommendations=5,
                    diversity_factor=0.3
                )
                
                prod_list = rec_response.recommended_items
                
                span.set_attribute("app.recommendation.source", rec_response.retrieval_source)
                span.set_attribute("app.recommendation.latency_ms", rec_response.latency_ms)
                span.set_attribute("app.recommendation.candidate_count", rec_response.candidate_count)
                
                server_logger.info(
                    "Two-tower recommendations generated",
                    correlation_id=correlation_id,
                    user_id=user_id,
                    recommendations_count=len(prod_list),
                    source=rec_response.retrieval_source,
                    latency_ms=round(rec_response.latency_ms, 2)
                )
                
            except Exception as e:
                server_logger.error(
                    "Two-tower recommendation failed, using fallback",
                    correlation_id=correlation_id,
                    error_type=type(e).__name__,
                    error=str(e)
                )
                
                if metrics_collector:
                    metrics_collector.record_error('grpc_handler', type(e).__name__)
                
                # Fall back to legacy behavior
                prod_list = get_product_list(request.product_ids)
                span.set_attribute("app.recommendation.source", "fallback_legacy")
        else:
            server_logger.info(
                "Using legacy recommendation service",
                correlation_id=correlation_id
            )
            
            # Legacy behavior
            prod_list = get_product_list(request.product_ids)
            span.set_attribute("app.recommendation.source", "legacy")
        
        span.set_attribute("app.products_recommended.count", len(prod_list))
        
        # Build and return response
        response = demo_pb2.ListRecommendationsResponse()
        response.product_ids.extend(prod_list)
        
        # Collect metrics
        total_time = (time.perf_counter() - start_time) * 1000
        rec_svc_metrics["app_recommendations_counter"].add(
            len(prod_list),
            {'recommendation.type': 'two_tower' if recommendation_engine else 'catalog'}
        )
        
        server_logger.info(
            "ListRecommendations completed",
            correlation_id=correlation_id,
            recommendations_count=len(prod_list),
            total_latency_ms=round(total_time, 2)
        )
        
        return response
    
    def Check(self, request, context):
        server_logger.debug("Health check requested")
        
        if recommendation_engine:
            health = recommendation_engine.health_check()
            if health['healthy']:
                return health_pb2.HealthCheckResponse(
                    status=health_pb2.HealthCheckResponse.SERVING
                )
            else:
                server_logger.warning(
                    "Health check failed",
                    components=health['components']
                )
                return health_pb2.HealthCheckResponse(
                    status=health_pb2.HealthCheckResponse.NOT_SERVING
                )
        
        return health_pb2.HealthCheckResponse(
            status=health_pb2.HealthCheckResponse.SERVING
        )
    
    def Watch(self, request, context):
        return health_pb2.HealthCheckResponse(
            status=health_pb2.HealthCheckResponse.UNIMPLEMENTED
        )


def get_product_list(request_product_ids):
    """Legacy product list function (fallback)."""
    global first_run
    global cached_ids
    
    with tracer.start_as_current_span("get_product_list") as span:
        max_responses = 5
        
        server_logger.debug(
            "Legacy get_product_list called",
            input_products=len(request_product_ids)
        )
        
        # Formulate the list of characters to list of strings
        request_product_ids_str = ''.join(request_product_ids)
        request_product_ids = request_product_ids_str.split(',')
        
        # Feature flag scenario - Cache Leak
        if check_feature_flag("recommendationCacheFailure"):
            span.set_attribute("app.recommendation.cache_enabled", True)
            if random.random() < 0.5 or first_run:
                first_run = False
                span.set_attribute("app.cache_hit", False)
                server_logger.info("Legacy get_product_list: cache miss")
                
                try:
                    cat_response = product_catalog_stub.ListProducts(demo_pb2.Empty())
                    response_ids = [x.id for x in cat_response.products]
                    cached_ids = cached_ids + response_ids
                    cached_ids = cached_ids + cached_ids[:len(cached_ids) // 4]
                    product_ids = cached_ids
                except Exception as e:
                    server_logger.error(
                        "Failed to fetch products from catalog",
                        error=str(e)
                    )
                    product_ids = []
            else:
                span.set_attribute("app.cache_hit", True)
                server_logger.info("Legacy get_product_list: cache hit")
                product_ids = cached_ids
        else:
            span.set_attribute("app.recommendation.cache_enabled", False)
            try:
                cat_response = product_catalog_stub.ListProducts(demo_pb2.Empty())
                product_ids = [x.id for x in cat_response.products]
            except Exception as e:
                server_logger.error(
                    "Failed to fetch products from catalog",
                    error=str(e)
                )
                product_ids = []
        
        span.set_attribute("app.products.count", len(product_ids))
        
        # Create a filtered list of products excluding the products received as input
        filtered_products = list(set(product_ids) - set(request_product_ids))
        num_products = len(filtered_products)
        span.set_attribute("app.filtered_products.count", num_products)
        
        num_return = min(max_responses, num_products)
        
        # Sample list of indices to return
        if num_products > 0:
            indices = random.sample(range(num_products), num_return)
            prod_list = [filtered_products[i] for i in indices]
        else:
            prod_list = []
        
        span.set_attribute("app.filtered_products.list", prod_list)
        
        server_logger.debug(
            "Legacy get_product_list completed",
            total_products=len(product_ids),
            filtered_products=num_products,
            returned_products=len(prod_list)
        )
        
        return prod_list


def must_map_env(key: str):
    value = os.environ.get(key)
    if value is None:
        server_logger.critical(
            f"Required environment variable not set: {key}"
        )
        raise Exception(f'{key} environment variable must be set')
    return value


def check_feature_flag(flag_name: str):
    try:
        client = api.get_client()
        return client.get_boolean_value(flag_name, False)
    except Exception as e:
        server_logger.warning(
            "Failed to check feature flag",
            flag_name=flag_name,
            error=str(e)
        )
        return False


def shutdown_handler(signum, frame):
    """Handle shutdown signals gracefully."""
    server_logger.info(
        "Received shutdown signal",
        signal=signum
    )
    
    if recommendation_engine:
        recommendation_engine.shutdown()
    
    server_logger.info("Shutdown complete")
    sys.exit(0)


if __name__ == "__main__":
    # Get service name
    service_name = must_map_env('OTEL_SERVICE_NAME')
    
    server_logger.info(
        "Starting recommendation service",
        service_name=service_name,
        python_version=sys.version
    )
    
    # Set up OpenFeature
    try:
        api.set_provider(FlagdProvider(
            host=os.environ.get('FLAGD_HOST', 'flagd'),
            port=os.environ.get('FLAGD_PORT', 8013)
        ))
        api.add_hooks([TracingHook()])
        server_logger.info("OpenFeature initialized")
    except Exception as e:
        server_logger.warning(
            "Failed to initialize OpenFeature",
            error=str(e)
        )
    
    # Initialize Traces and Metrics
    tracer = trace.get_tracer_provider().get_tracer(service_name)
    meter = metrics.get_meter_provider().get_meter(service_name)
    rec_svc_metrics = init_metrics(meter)
    metrics_collector = MetricsCollector(rec_svc_metrics)
    
    server_logger.info("Traces and metrics initialized")
    
    # Initialize Logs
    logger_provider = LoggerProvider(
        resource=Resource.create({'service.name': service_name}),
    )
    set_logger_provider(logger_provider)
    log_exporter = OTLPLogExporter(insecure=True)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
    handler = LoggingHandler(level=logging.NOTSET, logger_provider=logger_provider)
    
    # Attach OTLP handler to root logger
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)
    
    server_logger.info("OTLP logging initialized")
    
    # Initialize product catalog stub (for fallback)
    catalog_addr = must_map_env('PRODUCT_CATALOG_ADDR')
    server_logger.info(
        "Connecting to product catalog",
        address=catalog_addr
    )
    
    try:
        pc_channel = grpc.insecure_channel(catalog_addr)
        product_catalog_stub = demo_pb2_grpc.ProductCatalogServiceStub(pc_channel)
        server_logger.info("Product catalog connection established")
    except Exception as e:
        server_logger.error(
            "Failed to connect to product catalog",
            address=catalog_addr,
            error=str(e)
        )
    
    # Initialize Two-Tower Recommendation Engine
    use_two_tower = os.environ.get('USE_TWO_TOWER', 'true').lower() == 'true'
    
    if use_two_tower:
        try:
            server_logger.info("Initializing Two-Tower Recommendation Engine")

            recommendation_engine = TwoTowerRecommendationEngine(
                model_path=os.environ.get('MODEL_PATH'),
                use_frozen_random_model=os.environ.get('USE_FROZEN_MODEL', 'true').lower() == 'true',
                metrics_collector=metrics_collector
            )
            server_logger.info("Two-Tower Recommendation Engine initialized successfully")
        except Exception as e:
            server_logger.error(
                "Failed to initialize Two-Tower engine",
                error_type=type(e).__name__,
                error=str(e)
            )
            server_logger.info("Falling back to legacy recommendation service")
            recommendation_engine = None
    else:
        server_logger.info("Two-Tower engine disabled, using legacy service")
        recommendation_engine = None
    
    # Set up signal handlers
    signal.signal(signal.SIGTERM, shutdown_handler)
    signal.signal(signal.SIGINT, shutdown_handler)
    
    # Create gRPC server
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    
    # Add class to gRPC server
    service = RecommendationService()
    demo_pb2_grpc.add_RecommendationServiceServicer_to_server(service, server)
    health_pb2_grpc.add_HealthServicer_to_server(service, server)
    
    # Start server
    port = must_map_env('RECOMMENDATION_PORT')
    server.add_insecure_port(f'[::]:{port}')
    server.start()
    
    server_logger.info(
        "Recommendation service started",
        port=port,
        two_tower_enabled=recommendation_engine is not None
    )
    
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        shutdown_handler(signal.SIGINT, None)