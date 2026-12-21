"""
Configuration settings for the two-tower recommender system.
"""
import os
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class ModelConfig:
    """Two-tower model configuration."""
    user_embedding_dim: int = 128
    item_embedding_dim: int = 128
    hidden_dims: List[int] = field(default_factory=lambda: [256, 128])
    dropout_rate: float = 0.2
    learning_rate: float = 0.001
    batch_size: int = 256
    num_epochs: int = 10
    temperature: float = 0.05
    # Use NumPy-only mode for lightweight deployments
    use_numpy_only: bool = os.environ.get('USE_NUMPY_ONLY', 'false').lower() == 'true'


@dataclass
class FeatureStoreConfig:
    """Feature store configuration."""
    redis_host: str = os.environ.get('REDIS_HOST', 'localhost')
    redis_port: int = int(os.environ.get('REDIS_PORT', 6379))
    redis_db: int = int(os.environ.get('REDIS_DB', 0))
    redis_password: Optional[str] = os.environ.get('REDIS_PASSWORD')
    user_feature_ttl: int = 3600
    item_feature_ttl: int = 86400
    feature_cache_size: int = 10000
    # Disable Redis for standalone mode
    disable_redis: bool = os.environ.get('DISABLE_REDIS', 'false').lower() == 'true'


@dataclass
class VectorDBConfig:
    """Vector database configuration."""
    vector_db_type: str = os.environ.get('VECTOR_DB_TYPE', 'faiss')  # Default to FAISS
    milvus_host: str = os.environ.get('MILVUS_HOST', 'localhost')
    milvus_port: int = int(os.environ.get('MILVUS_PORT', 19530))
    collection_name: str = 'item_embeddings'
    embedding_dim: int = 128
    index_type: str = 'IVF_FLAT'
    metric_type: str = 'IP'
    nlist: int = 128
    top_k_candidates: int = 100


@dataclass
class DataCollectorConfig:
    """Data collector configuration."""
    kafka_bootstrap_servers: str = os.environ.get('KAFKA_BOOTSTRAP_SERVERS', 'localhost:9092')
    interaction_topic: str = 'user_interactions'
    training_data_topic: str = 'training_data'
    postgres_host: str = os.environ.get('POSTGRES_HOST', 'localhost')
    postgres_port: int = int(os.environ.get('POSTGRES_PORT', 5432))
    postgres_db: str = os.environ.get('POSTGRES_DB', 'recommendations')
    postgres_user: str = os.environ.get('POSTGRES_USER', 'postgres')
    postgres_password: str = os.environ.get('POSTGRES_PASSWORD', 'postgres')
    batch_size: int = 1000
    flush_interval_seconds: int = 60
    # Disable external data stores for standalone mode
    disable_external_stores: bool = os.environ.get('DISABLE_EXTERNAL_STORES', 'true').lower() == 'true'


@dataclass
class RankingConfig:
    """Ranking service configuration."""
    model_path: str = os.environ.get('MODEL_PATH', '/models/ranking_model.pt')
    num_candidates_to_rank: int = 100
    num_final_recommendations: int = 10
    use_feature_cross: bool = True
    ranking_batch_size: int = 64


@dataclass
class SystemConfig:
    """Overall system configuration."""
    model: ModelConfig = field(default_factory=ModelConfig)
    feature_store: FeatureStoreConfig = field(default_factory=FeatureStoreConfig)
    vector_db: VectorDBConfig = field(default_factory=VectorDBConfig)
    data_collector: DataCollectorConfig = field(default_factory=DataCollectorConfig)
    ranking: RankingConfig = field(default_factory=RankingConfig)
    
    # Service settings
    enable_online_learning: bool = os.environ.get('ENABLE_ONLINE_LEARNING', 'false').lower() == 'true'
    enable_ab_testing: bool = os.environ.get('ENABLE_AB_TESTING', 'false').lower() == 'true'
    fallback_to_popular: bool = True
    cache_recommendations: bool = True
    recommendation_cache_ttl: int = 300
    
    # Two-tower engine settings
    use_two_tower: bool = os.environ.get('USE_TWO_TOWER', 'true').lower() == 'true'
    use_frozen_model: bool = os.environ.get('USE_FROZEN_MODEL', 'true').lower() == 'true'


# Global configuration instance
config = SystemConfig()