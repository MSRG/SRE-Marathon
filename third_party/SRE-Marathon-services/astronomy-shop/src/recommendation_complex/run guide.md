# Running and Testing the Two-Tower Recommender System Locally (Without Docker)

## Quick Start Guide

### Step 1: Setup Python Environment

```bash
# Create a virtual environment
python3.12 -m venv venv

# Activate the virtual environment
# On Linux/Mac:
source venv/bin/activate
# On Windows:
# venv\Scripts\activate

# Upgrade pip
pip install --upgrade pip
```

### Step 2: Install Dependencies

Create a simplified `requirements.txt` for local testing:

```txt
# requirements-local.txt
# gRPC and Protocol Buffers
grpcio==1.60.0
grpcio-health-checking==1.71.0
grpcio-tools==1.60.0
protobuf==4.25.0

# OpenTelemetry
opentelemetry-api==1.22.0
opentelemetry-sdk==1.22.0
opentelemetry-exporter-otlp-proto-grpc==1.38.0
opentelemetry-distro==0.59b0
opentelemetry-instrumentation-grpc==0.43b0
opentelemetry-instrumentation-system-metrics==0.43b0

# OpenFeature
openfeature-sdk==0.5.0
openfeature-provider-flagd==0.2.3
openfeature-hooks-opentelemetry==0.2.0

# Logging
python-json-logger==4.0.0
python-dotenv==1.2.1

# System monitoring
psutil==7.0.0

# Two-Tower Dependencies
numpy>=1.26.0,<2.0.0
scipy>=1.11.0
redis==5.0.8
hiredis==2.3.2

# Optional: PyTorch (remove if using NumPy-only mode)
# torch==2.3.1

# Vector search (FAISS)
faiss-cpu==1.8.0
```

Install the dependencies:

```bash
pip install -r requirements-local.txt
```

### Step 3: Setup Mock Services

Since we're running without Docker, we need to mock the external services:

#### 3.1 Create Mock Product Catalog Service

Create `mock_product_catalog.py`:

```python
"""
Mock product catalog service for local testing.
"""
import grpc
from concurrent import futures
import sys
import logging

# Import your protobuf files
import demo_pb2
import demo_pb2_grpc

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('mock_catalog')


class MockProductCatalogService(demo_pb2_grpc.ProductCatalogServiceServicer):
    """Mock implementation of ProductCatalogService."""
    
    def __init__(self):
        # Generate mock products
        self.products = []
        for i in range(100):
            product = demo_pb2.Product()
            product.id = f"ITEM_{i:06d}"
            product.name = f"Product {i}"
            product.description = f"Description for product {i}"
            product.picture = f"/static/img/products/product_{i}.jpg"
            
            # Set price
            money = demo_pb2.Money()
            money.currency_code = "USD"
            money.units = 10 + (i % 100)
            money.nanos = 0
            product.price_usd.CopyFrom(money)
            
            product.categories.extend([f"category_{i % 10}"])
            
            self.products.append(product)
        
        logger.info(f"Mock catalog initialized with {len(self.products)} products")
    
    def ListProducts(self, request, context):
        """Return all products."""
        logger.info("ListProducts called")
        response = demo_pb2.ListProductsResponse()
        response.products.extend(self.products)
        return response
    
    def GetProduct(self, request, context):
        """Return specific product."""
        logger.info(f"GetProduct called for id: {request.id}")
        # Find product by ID
        for product in self.products:
            if product.id == request.id:
                return product
        
        # If not found, return first product
        if self.products:
            return self.products[0]
        
        context.set_code(grpc.StatusCode.NOT_FOUND)
        context.set_details('Product not found')
        return demo_pb2.Product()
    
    def SearchProducts(self, request, context):
        """Search products by query."""
        logger.info(f"SearchProducts called with query: {request.query}")
        response = demo_pb2.SearchProductsResponse()
        # Return all products for simplicity
        response.results.extend(self.products)
        return response


def serve():
    """Start the mock catalog service."""
    port = '3550'
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    demo_pb2_grpc.add_ProductCatalogServiceServicer_to_server(
        MockProductCatalogService(), server
    )
    server.add_insecure_port(f'[::]:{port}')
    server.start()
    logger.info(f'Mock Product Catalog Service started on port {port}')
    
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        logger.info('Shutting down mock catalog service')
        server.stop(0)


if __name__ == '__main__':
    serve()
```

#### 3.2 Create Mock Flag Service

Create `mock_flagd.py`:

```python
"""
Mock flagd service for local testing.
"""
import time
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('mock_flagd')


class MockFlagProvider:
    """Mock flag provider that returns default values."""
    
    def __init__(self):
        self.flags = {
            'recommendationCacheFailure': False
        }
        logger.info("Mock flag provider initialized")
    
    def get_boolean_value(self, flag_name, default_value):
        """Return boolean flag value."""
        value = self.flags.get(flag_name, default_value)
        logger.debug(f"Flag '{flag_name}' = {value}")
        return value


# Monkey patch OpenFeature to use mock provider
def patch_openfeature():
    """Patch OpenFeature to use mock provider for local testing."""
    try:
        from openfeature import api
        from openfeature.provider.provider import AbstractProvider
        from openfeature.flag_evaluation import FlagResolutionDetails
        
        class LocalMockProvider(AbstractProvider):
            def __init__(self):
                self.flags = {'recommendationCacheFailure': False}
            
            def resolve_boolean_details(self, flag_key, default_value, evaluation_context=None):
                value = self.flags.get(flag_key, default_value)
                return FlagResolutionDetails(
                    value=value,
                    reason='STATIC',
                    variant=str(value)
                )
        
        api.set_provider(LocalMockProvider())
        logger.info("OpenFeature patched with mock provider")
        
    except Exception as e:
        logger.warning(f"Could not patch OpenFeature: {e}")


if __name__ == '__main__':
    patch_openfeature()
```

### Step 4: Create Minimal Protobuf Definitions

If you don't have the protobuf files, create minimal versions:

Create `demo.proto`:

```protobuf
syntax = "proto3";

package hipstershop;

// Empty message
message Empty {}

// Money representation
message Money {
  string currency_code = 1;
  int64 units = 2;
  int32 nanos = 3;
}

// Product
message Product {
  string id = 1;
  string name = 2;
  string description = 3;
  string picture = 4;
  Money price_usd = 5;
  repeated string categories = 6;
}

// List products request/response
message ListProductsRequest {}

message ListProductsResponse {
  repeated Product products = 1;
}

// Get product request
message GetProductRequest {
  string id = 1;
}

// Search products request/response
message SearchProductsRequest {
  string query = 1;
}

message SearchProductsResponse {
  repeated Product results = 1;
}

// Recommendation request/response
message ListRecommendationsRequest {
  repeated string product_ids = 1;
  string user_id = 2;
}

message ListRecommendationsResponse {
  repeated string product_ids = 1;
}

// Product Catalog Service
service ProductCatalogService {
  rpc ListProducts(Empty) returns (ListProductsResponse);
  rpc GetProduct(GetProductRequest) returns (Product);
  rpc SearchProducts(SearchProductsRequest) returns (SearchProductsResponse);
}

// Recommendation Service
service RecommendationService {
  rpc ListRecommendations(ListRecommendationsRequest) returns (ListRecommendationsResponse);
}
```

Generate Python code from protobuf:

```bash
python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. demo.proto
```

This generates `demo_pb2.py` and `demo_pb2_grpc.py`.

### Step 5: Create Test Environment Configuration

Create `.env.local`:

```bash
# Service configuration
OTEL_SERVICE_NAME=recommendation-service
RECOMMENDATION_PORT=8080
PRODUCT_CATALOG_ADDR=localhost:3550

# Two-tower configuration
USE_TWO_TOWER=true
USE_FROZEN_MODEL=true
USE_NUMPY_ONLY=true

# Disable external services for local testing
DISABLE_REDIS=true
DISABLE_EXTERNAL_STORES=true

# Logging
LOG_LEVEL=DEBUG
LOG_FORMAT=text

# OpenTelemetry (optional - will log warnings if not available)
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317

# Feature flags
FLAGD_HOST=localhost
FLAGD_PORT=8013
```

Load environment variables:

```bash
# On Linux/Mac:
export $(cat .env.local | xargs)

# Or use python-dotenv
```

### Step 6: Create Test Runner Script

Create `run_local.py`:

```python
"""
Local test runner for the recommendation service.
"""
import os
import sys
import time
import subprocess
import signal
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('test_runner')


class ServiceRunner:
    """Manages running services for local testing."""
    
    def __init__(self):
        self.processes = []
    
    def start_service(self, name, script, port):
        """Start a service in a subprocess."""
        logger.info(f"Starting {name} on port {port}...")
        
        # Set environment variables
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        
        process = subprocess.Popen(
            [sys.executable, script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True
        )
        
        self.processes.append((name, process))
        logger.info(f"{name} started with PID {process.pid}")
        
        return process
    
    def wait_for_service(self, port, timeout=10):
        """Wait for a service to be ready."""
        import socket
        start_time = time.time()
        
        while time.time() - start_time < timeout:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                result = sock.connect_ex(('localhost', port))
                sock.close()
                
                if result == 0:
                    logger.info(f"Service on port {port} is ready")
                    return True
            except Exception:
                pass
            
            time.sleep(0.5)
        
        logger.warning(f"Service on port {port} not ready after {timeout}s")
        return False
    
    def stop_all(self):
        """Stop all services."""
        logger.info("Stopping all services...")
        
        for name, process in self.processes:
            logger.info(f"Stopping {name}...")
            process.terminate()
            
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning(f"{name} did not terminate gracefully, killing...")
                process.kill()
        
        logger.info("All services stopped")


def load_env_file(filepath='.env.local'):
    """Load environment variables from file."""
    if not Path(filepath).exists():
        logger.warning(f"Environment file {filepath} not found")
        return
    
    with open(filepath) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#'):
                key, value = line.split('=', 1)
                os.environ[key] = value
    
    logger.info(f"Loaded environment from {filepath}")


def main():
    """Run all services for local testing."""
    # Load environment
    load_env_file()
    
    runner = ServiceRunner()
    
    try:
        # Start mock product catalog
        catalog_process = runner.start_service(
            'Product Catalog',
            'mock_product_catalog.py',
            3550
        )
        
        # Wait for catalog to be ready
        runner.wait_for_service(3550)
        
        # Patch OpenFeature
        from mock_flagd import patch_openfeature
        patch_openfeature()
        
        # Start recommendation service
        rec_process = runner.start_service(
            'Recommendation Service',
            'recommendation_server.py',
            8080
        )
        
        # Wait for recommendation service to be ready
        runner.wait_for_service(8080)
        
        logger.info("\n" + "="*60)
        logger.info("All services started successfully!")
        logger.info("="*60)
        logger.info("\nServices running:")
        logger.info("  - Product Catalog: localhost:3550")
        logger.info("  - Recommendation Service: localhost:8080")
        logger.info("\nPress Ctrl+C to stop all services\n")
        logger.info("="*60 + "\n")
        
        # Monitor processes
        while True:
            time.sleep(1)
            
            # Check if any process died
            for name, process in runner.processes:
                if process.poll() is not None:
                    logger.error(f"{name} died unexpectedly!")
                    return
    
    except KeyboardInterrupt:
        logger.info("\nReceived interrupt signal")
    
    finally:
        runner.stop_all()


if __name__ == '__main__':
    main()
```

### Step 7: Create Simple Test Client

Create `test_client.py`:

```python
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
```

### Step 8: Run the System

#### Option A: Using the Test Runner (Recommended)

```bash
# Make sure you're in the virtual environment
source venv/bin/activate

# Run all services
python run_local.py
```

In another terminal:

```bash
# Run tests
source venv/bin/activate
python test_client.py
```

#### Option B: Manual Start (for debugging)

Terminal 1 - Product Catalog:
```bash
source venv/bin/activate
python mock_product_catalog.py
```

Terminal 2 - Recommendation Service:
```bash
source venv/bin/activate
export $(cat .env.local | xargs)
python recommendation_server.py
```

Terminal 3 - Test Client:
```bash
source venv/bin/activate
python test_client.py
```

### Step 9: Verify Everything Works

You should see logs like:

```
INFO:recommendation.server:Starting recommendation service
INFO:recommendation.engine:Initializing Two-Tower Recommendation Engine
INFO:recommendation.feature_store:Initializing feature store
INFO:recommendation.vector_db:Initializing FAISS vector database
INFO:recommendation.data_collector:Generating 50000 synthetic interactions
INFO:recommendation.engine:Starting item indexing
INFO:recommendation.engine:Item indexing complete
INFO:recommendation.server:Recommendation service started on port 8080
```

Then from the test client:

```
INFO:test_client:Testing recommendation service...
INFO:test_client:Test 1: Get recommendations with context items
INFO:test_client:✓ Received 5 recommendations in 45.23ms
INFO:test_client:  Recommendations: ['ITEM_000010', 'ITEM_000025', ...]
```

---

## Troubleshooting Local Setup

### Issue: Import errors

```bash
# Install missing dependencies
pip install <missing-package>

# Verify all imports
python -c "import recommendation_server"
```

### Issue: Port already in use

```bash
# Find and kill process using port 8080
lsof -ti:8080 | xargs kill -9

# Or change the port in .env.local
RECOMMENDATION_PORT=8081
```

### Issue: Services not connecting

```bash
# Check if services are running
lsof -i :3550  # Product catalog
lsof -i :8080  # Recommendation service

# Test connectivity
telnet localhost 8080
```

### Issue: FAISS not working

```bash
# Try installing with conda instead
conda install -c conda-forge faiss-cpu

# Or use pip with specific version
pip install faiss-cpu==1.7.4
```

### Issue: Out of memory

```bash
# Reduce synthetic data size in .env.local
export NUM_SYNTHETIC_INTERACTIONS=10000

# Or edit recommendation_server.py:
# interactions, samples = self.data_collector.bootstrap_with_synthetic_data(
#     num_interactions=10000  # Reduced from 50000
# )
```

---

## Running Specific Tests

### Test Feature Store Only

```python
# test_feature_store.py
from feature_store import FeatureStore
from schemas import UserFeatures, ItemFeatures

# Initialize
store = FeatureStore()
store.start()

# Test user features
user = UserFeatures(user_id="test_user", total_purchases=5)
store.set_user_features(user)
retrieved = store.get_user_features("test_user")
print(f"User features: {retrieved}")

# Test item features
item = ItemFeatures(item_id="test_item", name="Test Product", price=99.99)
store.set_item_features(item)
retrieved_item = store.get_item_features("test_item")
print(f"Item features: {retrieved_item}")

store.stop()
```

Run:
```bash
python test_feature_store.py
```

### Test Vector Database Only

```python
# test_vector_db.py
from vector_db import VectorDatabase
import numpy as np

# Initialize
db = VectorDatabase()

# Index some items
item_ids = [f"item_{i}" for i in range(100)]
embeddings = np.random.randn(100, 128).astype(np.float32)
embeddings = embeddings / np.linalg.norm(embeddings, axis=1, keepdims=True)

db.index_items(item_ids, embeddings)

# Search
query = np.random.randn(128).astype(np.float32)
query = query / np.linalg.norm(query)

candidates, scores = db.retrieve_candidates(query, top_k=10)
print(f"Found {len(candidates)} candidates")
print(f"Top 5: {candidates[:5]}")
print(f"Scores: {scores[:5]}")
```

Run:
```bash
python test_vector_db.py
```

### Test Model Only

```python
# test_model.py
from two_tower_model import TwoTowerModelManager
from schemas import UserFeatures, ItemFeatures

# Initialize
manager = TwoTowerModelManager(device='cpu', use_numpy_only=True)

# Test user embedding
user = UserFeatures(user_id="test", total_purchases=10, total_views=100)
user_emb = manager.get_user_embedding(user)
print(f"User embedding shape: {user_emb.shape}")

# Test item embeddings
items = [
    ItemFeatures(item_id=f"item_{i}", price=float(i*10), avg_rating=4.5)
    for i in range(5)
]
item_embs = manager.get_item_embeddings_batch(items)
print(f"Item embeddings shape: {item_embs.shape}")

# Compute scores
scores = manager.compute_scores(user_emb, item_embs)
print(f"Scores: {scores}")
```

Run:
```bash
python test_model.py
```

---

## Performance Profiling

### Profile Recommendation Latency

```python
# profile_recommendations.py
import cProfile
import pstats
from recommendation_server import TwoTowerRecommendationEngine

engine = TwoTowerRecommendationEngine(use_frozen_random_model=True)

def profile_request():
    response = engine.get_recommendations(
        user_id="profile_user",
        num_recommendations=10
    )
    return response

# Profile
profiler = cProfile.Profile()
profiler.enable()

for i in range(10):
    profile_request()

profiler.disable()

# Print stats
stats = pstats.Stats(profiler)
stats.sort_stats('cumulative')
stats.print_stats(20)
```

Run:
```bash
python profile_recommendations.py
```

---

This guide provides everything needed to run and test the two-tower recommender system locally without Docker. The mock services allow you to test the full functionality without external dependencies.