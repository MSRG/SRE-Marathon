# Two-Tower Recommender System

## Architecture

### Components

1. **Two-Tower Model** (`models/two_tower.py`)
   - User Tower: Encodes user features to embeddings
   - Item Tower: Encodes item features to embeddings
   - Scoring: Dot product between user and item embeddings
   - Current: Frozen random weights (MVP)
   - Future: Trainable weights with real interaction data

2. **Feature Store** (`models/feature_store.py`)
   - Stores user and item features
   - Fast in-memory access
   - Persistent cache on disk
   - Future: Redis/DynamoDB backend

3. **Vector Store** (`models/vector_store.py`)
   - Approximate Nearest Neighbor (ANN) search
   - Fast candidate retrieval
   - Current: Numpy-based brute force
   - Future: Faiss/Qdrant for scalability

4. **Model Server** (`serving/model_server.py`)
   - Orchestrates inference pipeline
   - Manages feature retrieval and vector search
   - Provides recommendation API

5. **Personalized Ranker** (`serving/ranker.py`)
   - Re-ranks candidates with business logic
   - Applies diversity and recency boosts
   - Context-aware scoring

## Quick Start

### 1. Run with Existing Service

The model is integrated into the existing recommendation server:

```bash
# Build and run
docker compose build recommendation
docker compose up recommendation
```

### 2. Environment Variables

```bash
# Optional model configuration
MODEL_PATH=/models/two_tower_model.pkl  # Path to trained model
USE_RANDOM_WEIGHTS=true                  # Use frozen random weights (MVP)
FEATURE_CACHE_DIR=/app/feature_cache     # Feature cache location
VECTOR_CACHE_PATH=/app/vector_cache/vectors.pkl  # Vector cache location
```

### 3. Test Recommendations

The service automatically initializes with the product catalog:

```python
# gRPC request
request = ListRecommendationsRequest(
    user_id="user123",
    product_ids=["OLJCESPC7Z"]  # Exclude these from recommendations
)

# Returns: Top-5 personalized recommendations
response = stub.ListRecommendations(request)
print(response.product_ids)
```

## How It Works

### Inference Pipeline

```
Request (user_id, excluded_items)
    ↓
1. Retrieve user features from Feature Store
    ↓
2. Encode user → User Embedding (User Tower)
    ↓
3. Search Vector Store for similar items (ANN search)
    ↓
4. Apply personalized re-ranking
    ↓
5. Return top-K recommendations
```

### Cold Start Handling

- **New Users**: Generate features from user_id hash (deterministic)
- **New Items**: Generate features from item_id hash (deterministic)
- **No History**: Fallback to product catalog

### Feature Flags

Toggle between ML model and legacy cache:

```python
# Use ML model (default)
recommendationCacheFailure = false

# Use legacy random cache
recommendationCacheFailure = true
```

## Performance

### Latency (single request)
- Feature retrieval: ~0.1ms
- User encoding: ~0.5ms
- Vector search: ~1-5ms (depends on catalog size)
- Re-ranking: ~0.5ms
- **Total: ~2-6ms**

### Throughput
- Supports 1000+ QPS on single instance
- Scales horizontally with load balancing

### Memory
- Model weights: ~1MB
- Feature cache: ~10KB per 1000 users/items
- Vector store: ~0.25MB per 1000 items (64-dim embeddings)

## Training (Future Enhancement)

### Data Collection

```python
from training.data_collector import InteractionCollector

collector = InteractionCollector()

# Log interactions
collector.log_interaction(
    user_id="user123",
    item_id="OLJCESPC7Z",
    interaction_type="click",
    context={"page": "homepage"}
)
```

### Training Pipeline

```python
from training.trainer import train_two_tower_model

# Train on collected data
model = train_two_tower_model(
    train_data_path="./data/interactions/",
    val_split=0.2,
    epochs=10,
    batch_size=256
)

# Save trained model
model.save_weights("./models/two_tower_model.pkl")
```

### Model Updates

```bash
# Deploy new model
cp trained_model.pkl /app/models/
export MODEL_PATH=/app/models/trained_model.pkl
export USE_RANDOM_WEIGHTS=false

# Restart service
docker compose restart recommendation
```

## Monitoring

### Key Metrics

```python
# OpenTelemetry spans track:
- app.recommendation.method: "two_tower_ml" or "legacy_cache"
- app.ml_recommendations: true/false
- app.products_recommended.count: number of recommendations
- app.recommendation.model: "two_tower"
```

### Health Check

```bash
# gRPC health check
grpc_health_probe -addr=localhost:8080

# Stats endpoint (future)
curl http://localhost:8080/stats
```

## Scaling

### Horizontal Scaling
- Stateless service (shared feature/vector cache)
- Deploy multiple replicas behind load balancer
- Cache warming on startup

### Vertical Scaling
- Increase workers: `max_workers=20`
- Batch processing for bulk requests
- GPU acceleration (future)

### Infrastructure

**Production Setup:**
```
┌─────────────────────────────────────┐
│     Load Balancer (gRPC)            │
└──────────┬──────────────────────────┘
           │
    ┌──────┴──────┬──────────┬────────┐
    │             │          │        │
┌───▼───┐    ┌───▼───┐  ┌───▼───┐  ...
│ Rec 1 │    │ Rec 2 │  │ Rec 3 │
└───┬───┘    └───┬───┘  └───┬───┘
    │            │          │
    └────────────┴──────────┴────────┐
                                     │
                    ┌────────────────▼─────┐
                    │  Redis (Features)     │
                    │  Qdrant (Vectors)     │
                    └──────────────────────┘
```

## Roadmap

### Phase 1: MVP (Current)
- ✅ Two-tower architecture
- ✅ Frozen random weights
- ✅ In-memory feature/vector stores
- ✅ Basic personalization

### Phase 2: Production
- [ ] Train on real interaction data
- [ ] Redis-backed feature store
- [ ] Qdrant/Faiss for vector search
- [ ] A/B testing framework
- [ ] Real-time model updates

### Phase 3: Advanced
- [ ] Deep learning features (BERT for text)
- [ ] Context-aware towers (time, device)
- [ ] Multi-objective optimization
- [ ] Online learning
- [ ] Exploration-exploitation (bandits)

## Troubleshooting

### Model not initializing
```bash
# Check logs
docker logs recommendation-service

# Common issues:
# 1. Product catalog unreachable
# 2. Cache directory permissions
# 3. Memory limits
```

### Poor recommendations
```bash
# Current: Using random weights (expected)
# Solution: Train model with real data

# Check if ML is being used:
# Look for log: "Using ML model for user: {user_id}"
```

### High latency
```bash
# Profile components:
# 1. Feature retrieval: Check cache hit rate
# 2. Vector search: Reduce catalog size or use ANN
# 3. Network: Check gRPC connection pool
```

## Development

### Run Tests
```bash
# Unit tests
python -m pytest tests/

# Integration tests
python -m pytest tests/integration/
```

### Local Development
```bash
# Install dependencies
pip install -r requirements.txt

# Run server locally
export OTEL_SERVICE_NAME=recommendation
export PRODUCT_CATALOG_ADDR=localhost:3550
export RECOMMENDATION_PORT=8080
python recommendation_server.py
```

## References

- [Two-Tower Models for Recommendations](https://research.google/pubs/pub48840/)
- [Approximate Nearest Neighbors](https://github.com/facebookresearch/faiss)
- [Feature Stores](https://www.featurestore.org/)