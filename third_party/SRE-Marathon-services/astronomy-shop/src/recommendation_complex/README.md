# Two-Tower Recommender System

A production-ready, scalable recommender system built on the two-tower neural network architecture. This system provides real-time personalized recommendations with support for online learning, feature stores, and vector-based candidate retrieval.

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [System Components](#system-components)
3. [Getting Started](#getting-started)
4. [Configuration](#configuration)
5. [API Reference](#api-reference)
6. [Training Pipeline](#training-pipeline)
7. [Deployment](#deployment)
8. [Monitoring](#monitoring)
9. [Performance Tuning](#performance-tuning)
10. [Troubleshooting](#troubleshooting)

---

## Architecture Overview

### High-Level Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                           TWO-TOWER RECOMMENDER SYSTEM                          │
└─────────────────────────────────────────────────────────────────────────────────┘

┌──────────────┐     ┌─────────────────────────────────────────────────────────────┐
│              │     │                    ONLINE SERVING PATH                       │
│   Client     │     │  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐  │
│  (Frontend)  │────▶│  │   gRPC      │  │   User      │  │   Two-Tower Model   │  │
│              │     │  │   Server    │──│   Feature   │──│   ┌─────────────┐   │  │
│              │     │  │             │  │   Lookup    │  │   │ User Tower  │   │  │
└──────────────┘     │  └─────────────┘  └─────────────┘  │   └──────┬──────┘   │  │
                     │         │                          │          │          │  │
                     │         ▼                          │          ▼          │  │
                     │  ┌─────────────────────────────────┤   User Embedding    │  │
                     │  │     Candidate Retrieval         │                     │  │
                     │  │  ┌───────────────────────────┐  └─────────────────────┘  │
                     │  │  │      Vector Database      │◀────────────┘             │
                     │  │  │  (Milvus/FAISS/Qdrant)    │                           │
                     │  │  │                           │  Item Embeddings          │
                     │  │  └───────────────────────────┘  (Pre-indexed)            │
                     │  └─────────────┬───────────────────────────────────────────┘│
                     │                │                                            │
                     │                ▼                                            │
                     │  ┌─────────────────────────────────────────────────────────┐│
                     │  │              RANKING & PERSONALIZATION                  ││
                     │  │  ┌─────────────┐  ┌─────────────┐  ┌─────────────────┐  ││
                     │  │  │  Candidate  │  │   Feature   │  │    Diversity    │  ││
                     │  │  │   Scoring   │──│   Boosting  │──│   Re-ranking    │──▶│
                     │  │  │             │  │             │  │     (MMR)       │  ││
                     │  │  └─────────────┘  └─────────────┘  └─────────────────┘  ││
                     │  └─────────────────────────────────────────────────────────┘│
                     └─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────────┐
│                           OFFLINE TRAINING PATH                                  │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────────┐ │
│  │   User      │  │  Negative   │  │  Training   │  │    Two-Tower Model      │ │
│  │ Interactions│──│  Sampling   │──│   Pipeline  │──│  ┌─────────┬─────────┐  │ │
│  │   (Kafka)   │  │             │  │             │  │  │  User   │  Item   │  │ │
│  └─────────────┘  └─────────────┘  └─────────────┘  │  │  Tower  │  Tower  │  │ │
│                                                      │  └─────────┴─────────┘  │ │
│                                                      └───────────┬─────────────┘ │
│                                                                  │               │
│                                                                  ▼               │
│  ┌─────────────────────────────────────────────────────────────────────────────┐│
│  │                        EMBEDDING INDEXING                                   ││
│  │  Item Embeddings ──▶ Vector Database    User Embeddings ──▶ Feature Store   ││
│  └─────────────────────────────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────────────┐
│                              DATA STORES                                         │
│  ┌─────────────────┐  ┌─────────────────┐  ┌─────────────────────────────────┐  │
│  │  Feature Store  │  │  Vector Database │  │        Interaction Store        │  │
│  │    (Redis)      │  │ (Milvus/FAISS)   │  │      (PostgreSQL/Kafka)         │  │
│  │                 │  │                  │  │                                 │  │
│  │ • User Features │  │ • Item Embeddings│  │ • Click Events                  │  │
│  │ • Item Features │  │ • ANN Index      │  │ • Purchase Events               │  │
│  │ • Embeddings    │  │ • Metadata       │  │ • View Events                   │  │
│  │ • Popular Items │  │                  │  │ • Training Samples              │  │
│  └─────────────────┘  └─────────────────┘  └─────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────────────┘
```

### Two-Tower Model Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         TWO-TOWER NEURAL NETWORK                            │
├────────────────────────────────┬────────────────────────────────────────────┤
│          USER TOWER            │              ITEM TOWER                    │
├────────────────────────────────┼────────────────────────────────────────────┤
│                                │                                            │
│  ┌──────────────────────────┐  │  ┌──────────────────────────┐              │
│  │     User ID Embedding    │  │  │     Item ID Embedding    │              │
│  │        (64 dim)          │  │  │        (64 dim)          │              │
│  └────────────┬─────────────┘  │  └────────────┬─────────────┘              │
│               │                │               │                            │
│  ┌────────────▼─────────────┐  │  ┌────────────▼─────────────┐              │
│  │  Category Embedding      │  │  │  Category Embedding      │              │
│  │        (32 dim)          │  │  │        (32 dim)          │              │
│  └────────────┬─────────────┘  │  └────────────┬─────────────┘              │
│               │                │               │                            │
│  ┌────────────▼─────────────┐  │  ┌────────────▼─────────────┐              │
│  │   Numerical Features     │  │  │     Brand Embedding      │              │
│  │   (age, purchases, etc)  │  │  │        (32 dim)          │              │
│  └────────────┬─────────────┘  │  └────────────┬─────────────┘              │
│               │                │               │                            │
│               ▼                │  ┌────────────▼─────────────┐              │
│  ┌──────────────────────────┐  │  │   Numerical Features     │              │
│  │       CONCATENATE        │  │  │   (price, ratings, etc)  │              │
│  └────────────┬─────────────┘  │  └────────────┬─────────────┘              │
│               │                │               │                            │
│               ▼                │               ▼                            │
│  ┌──────────────────────────┐  │  ┌──────────────────────────┐              │
│  │    Dense Layer (256)     │  │  │       CONCATENATE        │              │
│  │    BatchNorm + ReLU      │  │  └────────────┬─────────────┘              │
│  │    Dropout (0.2)         │  │               │                            │
│  └────────────┬─────────────┘  │               ▼                            │
│               │                │  ┌──────────────────────────┐              │
│               ▼                │  │    Dense Layer (256)     │              │
│  ┌──────────────────────────┐  │  │    BatchNorm + ReLU      │              │
│  │    Dense Layer (128)     │  │  │    Dropout (0.2)         │              │
│  │    BatchNorm + ReLU      │  │  └────────────┬─────────────┘              │
│  │    Dropout (0.2)         │  │               │                            │
│  └────────────┬─────────────┘  │               ▼                            │
│               │                │  ┌──────────────────────────┐              │
│               ▼                │  │    Dense Layer (128)     │              │
│  ┌──────────────────────────┐  │  │    BatchNorm + ReLU      │              │
│  │  Attention over Recent   │  │  │    Dropout (0.2)         │              │
│  │    Interacted Items      │  │  └────────────┬─────────────┘              │
│  │  (Multi-head Attention)  │  │               │                            │
│  └────────────┬─────────────┘  │               ▼                            │
│               │                │  ┌──────────────────────────┐              │
│               ▼                │  │   Output Layer (128)     │              │
│  ┌──────────────────────────┐  │  └────────────┬─────────────┘              │
│  │   Output Layer (128)     │  │               │                            │
│  └────────────┬─────────────┘  │               │                            │
│               │                │               │                            │
│               ▼                │               ▼                            │
│  ┌──────────────────────────┐  │  ┌──────────────────────────┐              │
│  │     L2 Normalize         │  │  │     L2 Normalize         │              │
│  └────────────┬─────────────┘  │  └────────────┬─────────────┘              │
│               │                │               │                            │
│               ▼                │               ▼                            │
│     USER EMBEDDING (128)       │      ITEM EMBEDDING (128)                  │
│               │                │               │                            │
└───────────────┼────────────────┴───────────────┼────────────────────────────┘
                │                                │
                └───────────────┬────────────────┘
                                │
                                ▼
                    ┌──────────────────────────┐
                    │   DOT PRODUCT SIMILARITY │
                    │   score = user · item    │
                    └──────────────────────────┘
```

---

## System Components

### 1. Two-Tower Model (`two_tower_model.py`)

The core neural network architecture that learns embeddings for users and items.

**Key Features:**
- **User Tower**: Encodes user features (demographics, behavior, preferences) into a dense vector
- **Item Tower**: Encodes item features (attributes, popularity, content) into a dense vector
- **Contrastive Learning**: Uses in-batch negatives for efficient training
- **Attention Mechanism**: Incorporates recent user interactions via multi-head attention

**Usage:**
```python
from two_tower_model import TwoTowerModel, TwoTowerModelManager

# For training
model = TwoTowerModel()
user_emb, item_emb, similarity = model(user_features, item_features, ...)

# For serving
manager = TwoTowerModelManager(model_path='./models/model.pt')
user_embedding = manager.get_user_embedding(user_features)
item_embeddings = manager.get_item_embeddings_batch(item_features_list)
```

### 2. Feature Store (`feature_store.py`)

Real-time feature serving with Redis backend.

**Key Features:**
- User and item feature storage with TTL
- Local caching for frequently accessed features
- Real-time feature updates from interactions
- Aggregated features (counts, averages over time windows)
- Embedding storage and retrieval

**Usage:**
```python
from feature_store import FeatureStore

store = FeatureStore()
store.start()

# Get features
user_features = store.get_user_features(user_id)
item_features = store.get_item_features_batch(item_ids)

# Update from interaction
store.update_user_features_from_interaction(user_id, interaction)
```

### 3. Vector Database (`vector_db.py`)

Approximate nearest neighbor search for candidate retrieval.

**Supported Backends:**
- Milvus (production)
- FAISS (local/fallback)
- Extensible to Qdrant, Pinecone

**Key Features:**
- High-performance ANN search
- Metadata filtering
- Automatic fallback

**Usage:**
```python
from vector_db import VectorDatabase

db = VectorDatabase()
db.index_items(item_ids, embeddings, metadata)

candidates, scores = db.retrieve_candidates(
    user_embedding,
    top_k=100,
    category_filter='electronics'
)
```

### 4. Data Collector (`data_collector.py`)

Online data collection and training data generation.

**Key Features:**
- Real-time interaction buffering
- Negative sampling strategies
- Synthetic data generation for cold start
- Training sample creation

**Usage:**
```python
from data_collector import DataCollector

collector = DataCollector()
collector.start()

# Bootstrap with synthetic data
interactions, samples = collector.bootstrap_with_synthetic_data(100000)

# Record real interactions
collector.record_interaction(interaction)

# Get training samples
samples = collector.get_training_samples(num_samples=10000)
```

### 5. Ranking Service (`ranking_service.py`)

Personalized ranking of candidates.

**Key Features:**
- Two-stage ranking (retrieval → scoring)
- Feature-based boosting
- Diversity re-ranking (MMR algorithm)
- Business rule integration

**Usage:**
```python
from ranking_service import RankingService

ranker = RankingService(model_manager, feature_store)
response = ranker.rank(request, user_embedding, candidates, scores)
```

### 6. Training Pipeline (`training_pipeline.py`)

End-to-end model training workflow.

**Key Features:**
- Batch training with validation
- Model evaluation metrics (Recall@K, NDCG@K, MRR)
- Checkpointing and model versioning
- Embedding indexing

**Usage:**
```python
from training_pipeline import run_training_pipeline

model_manager, data_collector = run_training_pipeline(
    num_synthetic_interactions=100000,
    num_epochs=10,
    output_model_path='./models/model.pt'
)
```

---

## Getting Started

### Prerequisites

- Python 3.10+
- Docker and Docker Compose
- Redis
- Milvus (optional, FAISS fallback available)

### Quick Start

1. **Clone the repository:**
```bash
git clone https://github.com/your-org/two-tower-recommender.git
cd two-tower-recommender
```

2. **Install dependencies:**
```bash
pip install -r requirements.txt
```

3. **Start infrastructure services:**
```bash
docker-compose up -d redis milvus etcd minio
```

4. **Run with synthetic data (frozen random model):**
```bash
export OTEL_SERVICE_NAME=recommendation-service
export RECOMMENDATION_PORT=8080
export PRODUCT_CATALOG_ADDR=localhost:3550
export REDIS_HOST=localhost
export USE_TWO_TOWER=true
export USE_FROZEN_MODEL=true

python recommendation_server.py
```

5. **Train a real model (optional):**
```bash
python training_pipeline.py
```

### Using Docker

```bash
# Build and run everything
docker-compose up --build

# Scale recommendation service
docker-compose up --scale recommendation-service=3
```

---

## Configuration

### Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `OTEL_SERVICE_NAME` | Service name for telemetry | Required |
| `RECOMMENDATION_PORT` | gRPC server port | Required |
| `PRODUCT_CATALOG_ADDR` | Product catalog service address | Required |
| `REDIS_HOST` | Redis host | `localhost` |
| `REDIS_PORT` | Redis port | `6379` |
| `MILVUS_HOST` | Milvus host | `localhost` |
| `MILVUS_PORT` | Milvus port | `19530` |
| `USE_TWO_TOWER` | Enable two-tower model | `true` |
| `USE_FROZEN_MODEL` | Use frozen random weights | `true` |
| `MODEL_PATH` | Path to trained model | None |
| `VECTOR_DB_TYPE` | Vector DB backend | `milvus` |

### Configuration File (`config.py`)

```python
from config import config

# Model configuration
config.model.embedding_dim = 128
config.model.hidden_dims = [256, 128]
config.model.learning_rate = 0.001
config.model.use_numpy_only = True

# Feature store
config.feature_store.disable_redis = True
config.feature_store.feature_cache_size = 10000

# Vector database
config.vector_db.top_k_candidates = 100
config.vector_db.embedding_dim = 128

# Ranking
config.ranking.num_final_recommendations = 10

```

---

## Logging & Troubleshooting

### Log Levels

| Level | Usage |
|-------|-------|
| `DEBUG` | Detailed diagnostic information |
| `INFO` | Confirmation of expected behavior |
| `WARNING` | Unexpected but handled situations |
| `ERROR` | Errors that need attention |
| `CRITICAL` | System-critical failures |

### Structured Log Format

All logs are JSON-formatted with consistent fields:

```json
{
  "timestamp": "2024-01-15T10:30:45.123Z",
  "level": "INFO",
  "service": "recommendation-service",
  "component": "engine",
  "correlation_id": "a1b2c3d4",
  "user_id": "USER_00001234",
  "message": "Request completed",
  "recommendations_count": 5,
  "source": "two_tower",
  "total_latency_ms": 45.23
}
```

### Key Log Messages for Troubleshooting

#### Startup Issues

```bash
# Look for these logs during startup
grep "Initializing" logs.json
grep "CRITICAL" logs.json
grep "Failed to" logs.json
```

**Common startup issues:**
- `"Failed to connect to Redis"` - Redis not available, will use local cache
- `"FAISS not installed"` - Install with `pip install faiss-cpu`
- `"Required environment variable not set"` - Check env vars

#### Request Issues

```bash
# Filter by correlation ID
grep "correlation_id.*a1b2c3d4" logs.json

# Find failed requests
grep "Request failed" logs.json
grep "fallback" logs.json
```

**Common request issues:**
- `"No candidates retrieved"` - Vector DB empty or filter too restrictive
- `"Using popular items fallback"` - Model failed, using fallback
- `"Cold start user"` - New user without history

#### Performance Issues

```bash
# Find slow operations
grep "latency_ms.*[0-9]{3,}" logs.json  # > 100ms

# Check cache performance
grep "cache_hit" logs.json
grep "cache_miss" logs.json
```

### Component Loggers

Each component has its own logger for targeted debugging:

```python
# Enable debug logging for specific component
import logging
logging.getLogger('recommendation.feature_store').setLevel(logging.DEBUG)
logging.getLogger('recommendation.vector_db').setLevel(logging.DEBUG)
logging.getLogger('recommendation.ranking').setLevel(logging.DEBUG)
```

### Request Tracing

Each request gets a unique correlation ID for end-to-end tracing:

```python
from logger import RequestLogger

# Automatic tracing in recommendation pipeline
req_logger = RequestLogger(user_id="user_123")
req_logger.log_stage("retrieval", candidates=100, latency_ms=25.5)
req_logger.log_stage("ranking", candidates=10, latency_ms=15.2)
req_logger.log_complete(recommendations=5)
```

### Health Check

```bash
# gRPC health check
grpcurl -plaintext localhost:8080 grpc.health.v1.Health/Check

# Detailed health status (from logs)
grep "Health check" logs.json
```

---

## Metrics & Monitoring

### Available Metrics

| Metric | Type | Description |
|--------|------|-------------|
| `app_recommendations_counter` | Counter | Total recommendations served |
| `app_recommendations_latency` | Histogram | End-to-end latency (ms) |
| `app_model_inference_latency` | Histogram | Model inference time (ms) |
| `app_vector_search_latency` | Histogram | Vector search time (ms) |
| `app_ranking_latency` | Histogram | Ranking time (ms) |
| `app_candidates_retrieved` | Histogram | Candidates from vector DB |
| `app_cache_hits` | Counter | Feature store cache hits |
| `app_cache_misses` | Counter | Feature store cache misses |
| `app_fallback_counter` | Counter | Fallback recommendations |
| `app_cold_start_users` | Counter | New users without history |
| `app_diversity_score` | Histogram | Result diversity (0-1) |
| `app_errors_total` | Counter | Errors by type |

### Prometheus Queries

```promql
# Request rate
rate(app_recommendations_counter_total[5m])

# P99 latency
histogram_quantile(0.99, rate(app_recommendations_latency_bucket[5m]))

# Cache hit rate
rate(app_cache_hits_total[5m]) / (rate(app_cache_hits_total[5m]) + rate(app_cache_misses_total[5m]))

# Fallback rate
rate(app_fallback_counter_total[5m]) / rate(app_recommendations_counter_total[5m])

# Error rate by component
sum by (component) (rate(app_errors_total[5m]))
```

### Alerting Rules

```yaml
groups:
  - name: recommendation-service
    rules:
      - alert: HighLatency
        expr: histogram_quantile(0.99, rate(app_recommendations_latency_bucket[5m])) > 200
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "P99 latency exceeds 200ms"
          
      - alert: HighFallbackRate
        expr: rate(app_fallback_counter_total[5m]) / rate(app_recommendations_counter_total[5m]) > 0.1
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Fallback rate exceeds 10%"
          
      - alert: HighErrorRate
        expr: sum(rate(app_errors_total[5m])) > 0.01
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Error rate exceeds 1%"
```

---



## API Reference

### gRPC Service

```protobuf
service RecommendationService {
  rpc ListRecommendations(ListRecommendationsRequest) 
      returns (ListRecommendationsResponse);
}

message ListRecommendationsRequest {
  repeated string product_ids = 1;  // Context items
  string user_id = 2;               // Optional user ID
}

message ListRecommendationsResponse {
  repeated string product_ids = 1;  // Recommended items
}
```

### Python API

```python
from recommendation_server import TwoTowerRecommendationEngine

engine = TwoTowerRecommendationEngine()

# Get recommendations
response = engine.get_recommendations(
    user_id="user_123",
    context_item_ids=["item_1", "item_2"],
    exclude_item_ids=["item_1", "item_2"],
    num_recommendations=10,
    category_filter="electronics",
    diversity_factor=0.3
)

print(response.recommended_items)
print(response.scores)
print(response.latency_ms)

# Record interaction
engine.record_interaction(
    user_id="user_123",
    item_id="item_456",
    interaction_type=InteractionType.CLICK
)
```

---

## Training Pipeline

### Data Flow

```
┌─────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│   Interactions  │────▶│    Negative     │────▶│    Training     │
│   (Real/Synth)  │     │    Sampling     │     │    Samples      │
└─────────────────┘     └─────────────────┘     └────────┬────────┘
                                                         │
                        ┌────────────────────────────────┘
                        ▼
┌─────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│   DataLoader    │────▶│   Two-Tower     │────▶│   Validation    │
│   (Batching)    │     │   Training      │     │   & Metrics     │
└─────────────────┘     └─────────────────┘     └────────┬────────┘
                                                         │
                        ┌────────────────────────────────┘
                        ▼
┌─────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│   Checkpoint    │────▶│    Embedding    │────▶│   Vector DB     │
│   Export        │     │    Indexing     │     │   Indexing      │
└─────────────────┘     └─────────────────┘     └─────────────────┘
```

### Training Script

```python
from training_pipeline import TwoTowerTrainer, run_training_pipeline
from data_collector import DataCollector

# Quick training with synthetic data
model_manager, collector = run_training_pipeline(
    num_synthetic_interactions=100000,
    num_epochs=10
)

# Or manual training
collector = DataCollector()
collector.bootstrap_with_synthetic_data(100000)

trainer = TwoTowerTrainer(checkpoint_dir='./checkpoints')
train_loader, val_loader, test_loader = trainer.prepare_data(collector)
trainer.initialize_model()
trainer.train(train_loader, val_loader, num_epochs=10)

# Evaluate
test_metrics = trainer.evaluator.evaluate(test_loader)
print(f"Test Recall@10: {test_metrics['recall@10']:.4f}")
print(f"Test MRR: {test_metrics['mrr']:.4f}")

# Export
manager = trainer.export_for_serving('./models/production_model.pt')
```

### Metrics

| Metric | Description |
|--------|-------------|
| `recall@k` | Fraction of positive items in top-k |
| `ndcg@k` | Normalized Discounted Cumulative Gain |
| `mrr` | Mean Reciprocal Rank |
| `loss` | Contrastive loss value |

---

## Deployment

### Production Architecture

```
                            ┌─────────────────┐
                            │  Load Balancer  │
                            └────────┬────────┘
                                     │
              ┌──────────────────────┼──────────────────────┐
              │                      │                      │
              ▼                      ▼                      ▼
     ┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
     │   Rec Service   │    │   Rec Service   │    │   Rec Service   │
     │   Instance 1    │    │   Instance 2    │    │   Instance 3    │
     └────────┬────────┘    └────────┬────────┘    └────────┬────────┘
              │                      │                      │
              └──────────────────────┼──────────────────────┘
                                     │
         ┌───────────────────────────┼───────────────────────────┐
         │                           │                           │
         ▼                           ▼                           ▼
┌─────────────────┐        ┌─────────────────┐        ┌─────────────────┐
│  Redis Cluster  │        │  Milvus Cluster │        │     Kafka       │
│  (Feature Store)│        │  (Vector DB)    │        │  (Events)       │
└─────────────────┘        └─────────────────┘        └─────────────────┘
```

### Kubernetes Deployment

```yaml
# recommendation-deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: recommendation-service
spec:
  replicas: 3
  selector:
    matchLabels:
      app: recommendation-service
  template:
    metadata:
      labels:
        app: recommendation-service
    spec:
      containers:
      - name: recommendation-service
        image: recommendation-service:latest
        ports:
        - containerPort: 8080
        resources:
          requests:
            memory: "512Mi"
            cpu: "500m"
          limits:
            memory: "2Gi"
            cpu: "2000m"
        env:
        - name: REDIS_HOST
          value: "redis-master"
        - name: MILVUS_HOST
          value: "milvus"
        livenessProbe:
          grpc:
            port: 8080
          initialDelaySeconds: 30
          periodSeconds: 10
        readinessProbe:
          grpc:
            port: 8080
          initialDelaySeconds: 5
          periodSeconds: 5
```

### Scaling Considerations

| Component | Scaling Strategy |
|-----------|-----------------|
| Recommendation Service | Horizontal (stateless) |
| Redis | Cluster mode, read replicas |
| Milvus | Distributed mode with sharding |
| Model | GPU instances for inference |

---


## Performance Tuning

### Latency Optimization

1. **Model Optimization:**
```python
# Use TorchScript for faster inference
model = torch.jit.script(model)

# Or ONNX Runtime
import onnxruntime
session = onnxruntime.InferenceSession("model.onnx")
```

2. **Batch Processing:**
```python
# Process multiple users in parallel
user_embeddings = model.get_user_embedding_batch(user_features_list)
```

3. **Caching:**
```python
# Cache user embeddings
config.feature_store.user_feature_ttl = 3600  # 1 hour

# Cache recommendations
config.cache_recommendations = True
config.recommendation_cache_ttl = 300  # 5 minutes
```

### Throughput Optimization

1. **Vector DB Tuning:**
```python
# Increase nprobe for better recall (trade-off with latency)
config.vector_db.nprobe = 16

# Use GPU index for Milvus
config.vector_db.index_type = 'GPU_IVF_FLAT'
```

2. **Connection Pooling:**
```python
# Redis connection pool
config.feature_store.redis_pool_size = 50
```

3. **Async Processing:**
```python
# Use async for non-blocking I/O
async def get_recommendations_async(user_id: str):
    user_features = await feature_store.get_user_features_async(user_id)
    candidates = await vector_db.retrieve_candidates_async(embedding)
    return await ranker.rank_async(candidates)
```

---

## Troubleshooting

### Common Issues

#### 1. Empty Recommendations

**Symptoms:** API returns empty list

**Causes:**
- Vector DB not indexed
- Feature store empty
- Model not loaded

**Solutions:**
```python
# Check vector DB health
db.health_check()

# Re-index items
indexer.index_all_items(items)

# Check model
print(f"Model loaded: {manager.model is not None}")
```

#### 2. High Latency

**Symptoms:** Latency > 200ms

**Causes:**
- Cold cache
- Vector DB under-provisioned
- Network issues

**Solutions:**
```python
# Warm up cache
for user_id in active_users:
    engine.get_recommendations(user_id)

# Check vector DB metrics
milvus_client.get_collection_stats()

# Profile
import cProfile
cProfile.run('engine.get_recommendations("user_1")')
```

#### 3. Fallback Triggered

**Symptoms:** `retrieval_source: fallback` in response

**Causes:**
- Vector DB unavailable
- User embedding computation failed
- No candidates match filters

**Solutions:**
```python
# Check Redis connection
feature_store.health_check()

# Check vector DB
vector_db.health_check()

# Relax filters
response = engine.get_recommendations(
    user_id=user_id,
    category_filter=None  # Remove category filter
)
```

### Debug Mode

```python
import logging
logging.basicConfig(level=logging.DEBUG)

# Enable detailed tracing
os.environ['OTEL_LOG_LEVEL'] = 'debug'
```

### Health Check Endpoints

```python
# gRPC health check
grpcurl -plaintext localhost:8080 grpc.health.v1.Health/Check

# Component health
feature_store.health_check()  # Redis
vector_db.health_check()      # Milvus/FAISS
```

---

## Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Add tests
5. Submit a pull request

## License

MIT License - see LICENSE file for details.