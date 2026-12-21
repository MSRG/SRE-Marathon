"""
Test client for the recommendation service.
"""
import grpc
import demo_pb2
import demo_pb2_grpc
import time
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('test_client')


def test_recommendations():
    """Test the recommendation service."""
    channel = grpc.insecure_channel('localhost:8080')
    stub = demo_pb2_grpc.RecommendationServiceStub(channel)
    
    logger.info("Testing recommendation service...")
    
    # Test 1: Get recommendations with context items
    logger.info("\nTest 1: Get recommendations with context items")
    request = demo_pb2.ListRecommendationsRequest()
    request.product_ids.extend(['ITEM_000001', 'ITEM_000002', 'ITEM_000003'])
    request.user_id = 'test_user_123'
    
    start_time = time.time()
    try:
        response = stub.ListRecommendations(request)
        elapsed_ms = (time.time() - start_time) * 1000
        
        logger.info(f"✓ Received {len(response.product_ids)} recommendations in {elapsed_ms:.2f}ms")
        logger.info(f"  Recommendations: {list(response.product_ids)}")
    except Exception as e:
        logger.error(f"✗ Request failed: {e}")
    
    # Test 2: Get recommendations without context
    logger.info("\nTest 2: Get recommendations without context (cold start)")
    request = demo_pb2.ListRecommendationsRequest()
    request.user_id = 'cold_start_user'
    
    start_time = time.time()
    try:
        response = stub.ListRecommendations(request)
        elapsed_ms = (time.time() - start_time) * 1000
        
        logger.info(f"✓ Received {len(response.product_ids)} recommendations in {elapsed_ms:.2f}ms")
        logger.info(f"  Recommendations: {list(response.product_ids)}")
    except Exception as e:
        logger.error(f"✗ Request failed: {e}")
    
    # Test 3: Multiple requests for different users
    logger.info("\nTest 3: Multiple requests for different users")
    user_ids = [f'user_{i}' for i in range(10)]
    
    total_time = 0
    for user_id in user_ids:
        request = demo_pb2.ListRecommendationsRequest()
        request.user_id = user_id
        request.product_ids.extend([f'ITEM_{i:06d}' for i in range(5)])
        
        start_time = time.time()
        try:
            response = stub.ListRecommendations(request)
            elapsed_ms = (time.time() - start_time) * 1000
            total_time += elapsed_ms
        except Exception as e:
            logger.error(f"✗ Request failed for {user_id}: {e}")
    
    avg_time = total_time / len(user_ids)
    logger.info(f"✓ Processed {len(user_ids)} requests")
    logger.info(f"  Average latency: {avg_time:.2f}ms")
    
    # Test 4: Health check
    logger.info("\nTest 4: Health check")
    try:
        from grpc_health.v1 import health_pb2, health_pb2_grpc
        
        health_stub = health_pb2_grpc.HealthStub(channel)
        health_request = health_pb2.HealthCheckRequest()
        health_response = health_stub.Check(health_request)
        
        status_map = {
            0: 'UNKNOWN',
            1: 'SERVING',
            2: 'NOT_SERVING',
            3: 'SERVICE_UNKNOWN'
        }
        
        status = status_map.get(health_response.status, 'UNKNOWN')
        logger.info(f"✓ Health check status: {status}")
    except Exception as e:
        logger.error(f"✗ Health check failed: {e}")
    
    logger.info("\nAll tests completed!")
    channel.close()


if __name__ == '__main__':
    # Wait a bit for services to be fully ready
    time.sleep(2)
    test_recommendations()