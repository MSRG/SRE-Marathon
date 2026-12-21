#!/usr/bin/python
# Python
import os
import random
from concurrent import futures
# Pip
import grpc
from opentelemetry import trace, metrics
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import (
    OTLPLogExporter,
)
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from openfeature import api
from openfeature.contrib.provider.flagd import FlagdProvider
from openfeature.contrib.hook.opentelemetry import TracingHook

# Local
import logging
import demo_pb2
import demo_pb2_grpc
from grpc_health.v1 import health_pb2
from grpc_health.v1 import health_pb2_grpc
from metrics import init_metrics

# Model serving
from serving.model_server import ModelServer
from serving.ranker import PersonalizedRanker

cached_ids = []
first_run = True

# Initialize model server (global)
model_server = None
ranker = PersonalizedRanker()

class RecommendationService(demo_pb2_grpc.RecommendationServiceServicer):
    def ListRecommendations(self, request, context):
        prod_list = get_product_list(request.product_ids, request.user_id)
        span = trace.get_current_span()
        span.set_attribute("app.products_recommended.count", len(prod_list))
        span.set_attribute("app.recommendation.model", "two_tower")
        logger.info(f"Receive ListRecommendations for product ids:{prod_list}")
        
        # build and return response
        response = demo_pb2.ListRecommendationsResponse()
        response.product_ids.extend(prod_list)
        
        # Collect metrics for this service
        rec_svc_metrics["app_recommendations_counter"].add(len(prod_list), 
            {'recommendation.type': 'two_tower_ml'})
        
        return response
    
    def Check(self, request, context):
        return health_pb2.HealthCheckResponse(
            status=health_pb2.HealthCheckResponse.SERVING)
    
    def Watch(self, request, context):
        return health_pb2.HealthCheckResponse(
            status=health_pb2.HealthCheckResponse.UNIMPLEMENTED)

def get_product_list(request_product_ids, user_id="default"):
    global first_run
    global cached_ids
    global model_server
    
    with tracer.start_as_current_span("get_product_list") as span:
        max_responses = 5
        
        # Formulate the list of characters to list of strings
        request_product_ids_str = ''.join(request_product_ids)
        request_product_ids = request_product_ids_str.split(',') if request_product_ids_str else []
        
        # Feature flag scenario - Cache Leak (keep for compatibility)
        if check_feature_flag("recommendationCacheFailure"):
            span.set_attribute("app.recommendation.cache_enabled", True)
            span.set_attribute("app.recommendation.method", "legacy_cache")
            
            if random.random() < 0.5 or first_run:
                first_run = False
                span.set_attribute("app.cache_hit", False)
                logger.info("get_product_list: cache miss")
                cat_response = product_catalog_stub.ListProducts(demo_pb2.Empty())
                response_ids = [x.id for x in cat_response.products]
                cached_ids = cached_ids + response_ids
                cached_ids = cached_ids + cached_ids[:len(cached_ids) // 4]
                product_ids = cached_ids
            else:
                span.set_attribute("app.cache_hit", True)
                logger.info("get_product_list: cache hit")
                product_ids = cached_ids
        else:
            # Use ML model for recommendations
            span.set_attribute("app.recommendation.cache_enabled", False)
            span.set_attribute("app.recommendation.method", "two_tower_ml")
            
            if model_server is not None:
                try:
                    # Get ML-based recommendations
                    logger.info(f"Using ML model for user: {user_id}")
                    recommended_ids = model_server.get_recommendations(
                        user_id=user_id,
                        excluded_product_ids=request_product_ids,
                        top_k=max_responses * 2,  # Get more for re-ranking
                        api = api
                    )
                    
                    # Apply personalized ranking
                    product_ids = ranker.rank_with_context(
                        [(pid, 1.0) for pid in recommended_ids],
                        context={'diversity': True}
                    )
                    
                    span.set_attribute("app.ml_recommendations", True)
                except Exception as e:
                    logger.error(f"ML recommendation failed: {e}, falling back to catalog")
                    cat_response = product_catalog_stub.ListProducts(demo_pb2.Empty())
                    product_ids = [x.id for x in cat_response.products]
                    span.set_attribute("app.ml_recommendations", False)
            else:
                # Fallback to catalog
                logger.info("Model server not initialized, using catalog")
                cat_response = product_catalog_stub.ListProducts(demo_pb2.Empty())
                product_ids = [x.id for x in cat_response.products]
                span.set_attribute("app.ml_recommendations", False)
        
        span.set_attribute("app.products.count", len(product_ids))
        
        # Create a filtered list of products excluding the products received as input
        filtered_products = list(set(product_ids) - set(request_product_ids))
        num_products = len(filtered_products)
        span.set_attribute("app.filtered_products.count", num_products)
        
        num_return = min(max_responses, num_products)
        
        # Sample list of indices to return
        if num_products > 0:
            if num_return >= num_products:
                prod_list = filtered_products
            else:
                indices = random.sample(range(num_products), num_return)
                # Fetch product ids from indices
                prod_list = [filtered_products[i] for i in indices]
        else:
            prod_list = []
        
        span.set_attribute("app.filtered_products.list", prod_list)
        return prod_list

def must_map_env(key: str):
    value = os.environ.get(key)
    if value is None:
        raise Exception(f'{key} environment variable must be set')
    return value

def check_feature_flag(flag_name: str):
    # Initialize OpenFeature
    client = api.get_client()
    return client.get_boolean_value("recommendationCacheFailure", False)

def initialize_model_server():
    """Initialize ML model server"""
    global model_server
    
    try:
        logger.info("🤖 Initializing ML Model Server...")
        
        # Initialize model server
        model_server = ModelServer(
            model_path=os.environ.get('MODEL_PATH'),
            feature_cache_dir=os.environ.get('FEATURE_CACHE_DIR', './feature_cache'),
            vector_cache_path=os.environ.get('VECTOR_CACHE_PATH', './vector_cache/vectors.pkl'),
            use_random_weights=os.environ.get('USE_RANDOM_WEIGHTS', 'true').lower() == 'true'
        )
        
        # Initialize catalog
        logger.info("📦 Fetching product catalog...")
        cat_response = product_catalog_stub.ListProducts(demo_pb2.Empty())
        product_ids = [x.id for x in cat_response.products]
        
        logger.info(f"Found {len(product_ids)} products in catalog")
        model_server.initialize_catalog(product_ids)
        
        # Log stats
        stats = model_server.get_server_stats()
        logger.info(f"✓ Model Server Stats: {stats}")
        
    except Exception as e:
        logger.error(f"Failed to initialize model server: {e}")
        logger.warning("⚠️  Running without ML model, will use fallback recommendations")
        model_server = None

if __name__ == "__main__":
    service_name = must_map_env('OTEL_SERVICE_NAME')
    api.set_provider(FlagdProvider(host=os.environ.get('FLAGD_HOST', 'flagd'), 
        port=os.environ.get('FLAGD_PORT', 8013)))
    api.add_hooks([TracingHook()])
    
    # Initialize Traces and Metrics
    tracer = trace.get_tracer_provider().get_tracer(service_name)
    meter = metrics.get_meter_provider().get_meter(service_name)
    rec_svc_metrics = init_metrics(meter)
    
    # Initialize Logs
    logger_provider = LoggerProvider(
        resource=Resource.create(
            {
                'service.name': service_name,
            }
        ),
    )
    set_logger_provider(logger_provider)
    log_exporter = OTLPLogExporter(insecure=True)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
    handler = LoggingHandler(level=logging.NOTSET, logger_provider=logger_provider)
    
    # Attach OTLP handler to logger
    logger = logging.getLogger('main')
    logger.addHandler(handler)
    
    catalog_addr = must_map_env('PRODUCT_CATALOG_ADDR')
    pc_channel = grpc.insecure_channel(catalog_addr)
    product_catalog_stub = demo_pb2_grpc.ProductCatalogServiceStub(pc_channel)
    
    # Initialize ML model server
    initialize_model_server()
    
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
    logger.info(f'🚀 Recommendation service started, listening on port {port}')
    logger.info(f'📊 ML Model: {"Enabled" if model_server else "Disabled (Fallback mode)"}')
    server.wait_for_termination()