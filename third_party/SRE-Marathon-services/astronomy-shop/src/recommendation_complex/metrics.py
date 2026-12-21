"""
Metrics module for the recommendation service.

Provides OpenTelemetry metrics for monitoring:
- Recommendation counts and types
- Latency measurements
- Cache performance
- Model inference performance
- Vector search performance
- Fallback usage
- Error tracking
"""
import time
from typing import Dict, Any, Optional
from contextlib import contextmanager

from logger import ComponentLogger

metrics_logger = ComponentLogger('metrics')


def init_metrics(meter):
    """
    Initialize metrics for the recommendation service.
    
    Args:
        meter: OpenTelemetry meter instance
    
    Returns:
        Dictionary of metric instruments
    """
    
    metrics_logger.info("Initializing recommendation service metrics")
    
    # ===== Original Metrics =====
    
    # Recommendations counter
    app_recommendations_counter = meter.create_counter(
        'app_recommendations_counter',
        unit='recommendations',
        description="Counts the total number of given recommendations"
    )
    
    # ===== Two-Tower Recommender Metrics =====
    
    # Recommendation latency histogram
    app_recommendations_latency = meter.create_histogram(
        'app_recommendations_latency',
        unit='ms',
        description="End-to-end latency of recommendation requests"
    )
    
    # Model inference latency
    app_model_inference_latency = meter.create_histogram(
        'app_model_inference_latency',
        unit='ms',
        description="Latency of two-tower model inference"
    )
    
    # Vector search latency
    app_vector_search_latency = meter.create_histogram(
        'app_vector_search_latency',
        unit='ms',
        description="Latency of vector database candidate retrieval"
    )
    
    # Ranking latency
    app_ranking_latency = meter.create_histogram(
        'app_ranking_latency',
        unit='ms',
        description="Latency of candidate ranking and re-ranking"
    )
    
    # Feature store latency
    app_feature_store_latency = meter.create_histogram(
        'app_feature_store_latency',
        unit='ms',
        description="Latency of feature store lookups"
    )
    
    # Candidates retrieved histogram
    app_candidates_retrieved = meter.create_histogram(
        'app_candidates_retrieved',
        unit='candidates',
        description="Number of candidates retrieved from vector database"
    )
    
    # Cache hits counter
    app_cache_hits = meter.create_counter(
        'app_cache_hits',
        unit='hits',
        description="Number of cache hits in feature store"
    )
    
    # Cache misses counter
    app_cache_misses = meter.create_counter(
        'app_cache_misses',
        unit='misses',
        description="Number of cache misses in feature store"
    )
    
    # Fallback counter
    app_fallback_counter = meter.create_counter(
        'app_fallback_counter',
        unit='fallbacks',
        description="Number of times fallback recommendations were used"
    )
    
    # Two-tower recommendations counter (by source)
    app_two_tower_recommendations = meter.create_counter(
        'app_two_tower_recommendations',
        unit='recommendations',
        description="Recommendations served by two-tower model"
    )
    
    # User embedding computation counter
    app_user_embeddings_computed = meter.create_counter(
        'app_user_embeddings_computed',
        unit='embeddings',
        description="Number of user embeddings computed"
    )
    
    # Interactions recorded counter
    app_interactions_recorded = meter.create_counter(
        'app_interactions_recorded',
        unit='interactions',
        description="Number of user interactions recorded for online learning"
    )
    
    # Cold start users counter
    app_cold_start_users = meter.create_counter(
        'app_cold_start_users',
        unit='users',
        description="Number of cold start users (no prior history)"
    )
    
    # Diversity score histogram
    app_diversity_score = meter.create_histogram(
        'app_diversity_score',
        unit='score',
        description="Diversity score of recommendation results (0-1)"
    )
    
    # Error counters
    app_errors_total = meter.create_counter(
        'app_errors_total',
        unit='errors',
        description="Total number of errors by type and component"
    )
    
    # Component health
    app_component_health = meter.create_counter(
        'app_component_health_checks',
        unit='checks',
        description="Health check results by component"
    )
    
    # Build metrics dictionary
    rec_svc_metrics = {
        # Original
        "app_recommendations_counter": app_recommendations_counter,
        
        # Latency metrics
        "app_recommendations_latency": app_recommendations_latency,
        "app_model_inference_latency": app_model_inference_latency,
        "app_vector_search_latency": app_vector_search_latency,
        "app_ranking_latency": app_ranking_latency,
        "app_feature_store_latency": app_feature_store_latency,
        
        # Throughput metrics
        "app_candidates_retrieved": app_candidates_retrieved,
        "app_two_tower_recommendations": app_two_tower_recommendations,
        "app_user_embeddings_computed": app_user_embeddings_computed,
        "app_interactions_recorded": app_interactions_recorded,
        
        # Cache metrics
        "app_cache_hits": app_cache_hits,
        "app_cache_misses": app_cache_misses,
        
        # Quality metrics
        "app_fallback_counter": app_fallback_counter,
        "app_cold_start_users": app_cold_start_users,
        "app_diversity_score": app_diversity_score,
        
        # Error metrics
        "app_errors_total": app_errors_total,
        "app_component_health": app_component_health,
    }
    
    metrics_logger.info(
        "Metrics initialized successfully",
        metrics_count=len(rec_svc_metrics)
    )
    
    return rec_svc_metrics


class MetricsCollector:
    """
    Helper class for collecting metrics throughout the recommendation pipeline.
    
    Usage:
        collector = MetricsCollector(rec_svc_metrics)
        
        with collector.measure_latency('app_recommendations_latency'):
            # ... recommendation logic ...
        
        collector.increment('app_recommendations_counter', 5, {'type': 'two_tower'})
    """
    
    def __init__(self, metrics_dict: dict):
        self.metrics = metrics_dict
        self.logger = ComponentLogger('metrics_collector')
    
    def increment(self, metric_name: str, value: int = 1, attributes: dict = None):
        """Increment a counter metric."""
        if metric_name in self.metrics:
            self.metrics[metric_name].add(value, attributes or {})
            self.logger.debug(
                f"Incremented {metric_name}",
                metric=metric_name,
                value=value,
                attributes=attributes
            )
        else:
            self.logger.warning(
                f"Unknown metric: {metric_name}",
                metric=metric_name
            )
    
    def record(self, metric_name: str, value: float, attributes: dict = None):
        """Record a value to a histogram metric."""
        if metric_name in self.metrics:
            self.metrics[metric_name].record(value, attributes or {})
            self.logger.debug(
                f"Recorded {metric_name}",
                metric=metric_name,
                value=value,
                attributes=attributes
            )
        else:
            self.logger.warning(
                f"Unknown metric: {metric_name}",
                metric=metric_name
            )
    
    def record_error(self, component: str, error_type: str):
        """Record an error occurrence."""
        self.increment(
            'app_errors_total',
            1,
            {'component': component, 'error_type': error_type}
        )
    
    def record_health_check(self, component: str, healthy: bool):
        """Record a health check result."""
        self.increment(
            'app_component_health',
            1,
            {'component': component, 'status': 'healthy' if healthy else 'unhealthy'}
        )
    
    @contextmanager
    def measure_latency(self, metric_name: str, attributes: dict = None):
        """Context manager for measuring operation latency."""
        start_time = time.perf_counter()
        try:
            yield
        finally:
            elapsed_ms = (time.perf_counter() - start_time) * 1000
            self.record(metric_name, elapsed_ms, attributes)
    
    def measure_operation(self, metric_name: str, attributes: dict = None):
        """Decorator for measuring function latency."""
        def decorator(func):
            def wrapper(*args, **kwargs):
                with self.measure_latency(metric_name, attributes):
                    return func(*args, **kwargs)
            return wrapper
        return decorator


def compute_diversity_score(item_categories: list, item_brands: list) -> float:
    """
    Compute diversity score for a set of recommended items.
    
    Args:
        item_categories: List of category values for recommended items
        item_brands: List of brand values for recommended items
    
    Returns:
        Diversity score between 0 and 1 (higher = more diverse)
    """
    if not item_categories:
        return 0.0
    
    n = len(item_categories)
    
    # Category diversity
    unique_categories = len(set(item_categories))
    category_diversity = unique_categories / n
    
    # Brand diversity
    unique_brands = len(set(item_brands)) if item_brands else n
    brand_diversity = unique_brands / n
    
    # Combined score (weighted average)
    diversity_score = 0.6 * category_diversity + 0.4 * brand_diversity
    
    metrics_logger.debug(
        "Computed diversity score",
        score=round(diversity_score, 3),
        unique_categories=unique_categories,
        unique_brands=unique_brands,
        total_items=n
    )
    
    return diversity_score