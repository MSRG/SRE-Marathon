"""
Data schemas for the recommender system.
"""
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any
from datetime import datetime
from enum import Enum
import json


class InteractionType(Enum):
    """Types of user-item interactions."""
    VIEW = "view"
    CLICK = "click"
    ADD_TO_CART = "add_to_cart"
    PURCHASE = "purchase"
    RATING = "rating"
    SEARCH = "search"


@dataclass
class UserFeatures:
    """User feature schema for the feature store."""
    user_id: str
    # Demographic features
    age_bucket: Optional[int] = None
    gender: Optional[str] = None
    location: Optional[str] = None
    
    # Behavioral features
    total_purchases: int = 0
    total_views: int = 0
    avg_session_duration: float = 0.0
    days_since_last_purchase: int = -1
    
    # Preference features
    preferred_categories: List[str] = field(default_factory=list)
    preferred_price_range: Optional[tuple] = None
    
    # Real-time features
    recent_views: List[str] = field(default_factory=list)  # Last N viewed items
    recent_purchases: List[str] = field(default_factory=list)
    session_items: List[str] = field(default_factory=list)
    
    # Embedding
    embedding: Optional[List[float]] = None
    
    # Metadata
    last_updated: datetime = field(default_factory=datetime.utcnow)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'user_id': self.user_id,
            'age_bucket': self.age_bucket,
            'gender': self.gender,
            'location': self.location,
            'total_purchases': self.total_purchases,
            'total_views': self.total_views,
            'avg_session_duration': self.avg_session_duration,
            'days_since_last_purchase': self.days_since_last_purchase,
            'preferred_categories': self.preferred_categories,
            'preferred_price_range': self.preferred_price_range,
            'recent_views': self.recent_views,
            'recent_purchases': self.recent_purchases,
            'session_items': self.session_items,
            'embedding': self.embedding,
            'last_updated': self.last_updated.isoformat()
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'UserFeatures':
        if 'last_updated' in data and isinstance(data['last_updated'], str):
            data['last_updated'] = datetime.fromisoformat(data['last_updated'])
        return cls(**data)
    
    def to_feature_vector(self) -> List[float]:
        """Convert to numerical feature vector for model input."""
        features = []
        # Encode categorical and numerical features
        features.append(float(self.age_bucket or 0))
        features.append(float(self.total_purchases))
        features.append(float(self.total_views))
        features.append(self.avg_session_duration)
        features.append(float(self.days_since_last_purchase) if self.days_since_last_purchase >= 0 else -1.0)
        features.append(float(len(self.preferred_categories)))
        features.append(float(len(self.recent_views)))
        features.append(float(len(self.recent_purchases)))
        return features


@dataclass
class ItemFeatures:
    """Item feature schema for the feature store."""
    item_id: str
    
    # Basic attributes
    name: str = ""
    category: str = ""
    subcategory: str = ""
    brand: str = ""
    
    # Price features
    price: float = 0.0
    original_price: float = 0.0
    discount_percentage: float = 0.0
    
    # Popularity features
    total_views: int = 0
    total_purchases: int = 0
    avg_rating: float = 0.0
    num_ratings: int = 0
    
    # Temporal features
    days_since_added: int = 0
    is_new: bool = False
    is_trending: bool = False
    
    # Content features
    description_embedding: Optional[List[float]] = None
    image_embedding: Optional[List[float]] = None
    
    # Final embedding
    embedding: Optional[List[float]] = None
    
    # Metadata
    last_updated: datetime = field(default_factory=datetime.utcnow)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'item_id': self.item_id,
            'name': self.name,
            'category': self.category,
            'subcategory': self.subcategory,
            'brand': self.brand,
            'price': self.price,
            'original_price': self.original_price,
            'discount_percentage': self.discount_percentage,
            'total_views': self.total_views,
            'total_purchases': self.total_purchases,
            'avg_rating': self.avg_rating,
            'num_ratings': self.num_ratings,
            'days_since_added': self.days_since_added,
            'is_new': self.is_new,
            'is_trending': self.is_trending,
            'description_embedding': self.description_embedding,
            'image_embedding': self.image_embedding,
            'embedding': self.embedding,
            'last_updated': self.last_updated.isoformat()
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'ItemFeatures':
        if 'last_updated' in data and isinstance(data['last_updated'], str):
            data['last_updated'] = datetime.fromisoformat(data['last_updated'])
        return cls(**data)
    
    def to_feature_vector(self) -> List[float]:
        """Convert to numerical feature vector for model input."""
        features = []
        features.append(self.price)
        features.append(self.discount_percentage)
        features.append(float(self.total_views))
        features.append(float(self.total_purchases))
        features.append(self.avg_rating)
        features.append(float(self.num_ratings))
        features.append(float(self.days_since_added))
        features.append(float(self.is_new))
        features.append(float(self.is_trending))
        return features


@dataclass
class UserInteraction:
    """User interaction event schema."""
    user_id: str
    item_id: str
    interaction_type: InteractionType
    timestamp: datetime = field(default_factory=datetime.utcnow)
    
    # Context features
    session_id: Optional[str] = None
    device_type: Optional[str] = None
    platform: Optional[str] = None
    referrer: Optional[str] = None
    
    # Interaction details
    duration_seconds: Optional[float] = None  # For views
    rating_value: Optional[float] = None  # For ratings
    position_in_list: Optional[int] = None  # For clicks
    search_query: Optional[str] = None  # For search-based interactions
    
    # Price at time of interaction
    price_at_interaction: Optional[float] = None
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'user_id': self.user_id,
            'item_id': self.item_id,
            'interaction_type': self.interaction_type.value,
            'timestamp': self.timestamp.isoformat(),
            'session_id': self.session_id,
            'device_type': self.device_type,
            'platform': self.platform,
            'referrer': self.referrer,
            'duration_seconds': self.duration_seconds,
            'rating_value': self.rating_value,
            'position_in_list': self.position_in_list,
            'search_query': self.search_query,
            'price_at_interaction': self.price_at_interaction
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'UserInteraction':
        data['interaction_type'] = InteractionType(data['interaction_type'])
        if 'timestamp' in data and isinstance(data['timestamp'], str):
            data['timestamp'] = datetime.fromisoformat(data['timestamp'])
        return cls(**data)


@dataclass
class TrainingSample:
    """Training sample for the two-tower model."""
    user_id: str
    positive_item_id: str
    negative_item_ids: List[str] = field(default_factory=list)
    
    user_features: Optional[List[float]] = None
    positive_item_features: Optional[List[float]] = None
    negative_item_features: Optional[List[List[float]]] = None
    
    # Label and weight
    label: float = 1.0
    sample_weight: float = 1.0
    
    # Metadata
    timestamp: datetime = field(default_factory=datetime.utcnow)
    interaction_type: Optional[InteractionType] = None


@dataclass
class RecommendationRequest:
    """Request for recommendations."""
    user_id: str
    context_item_ids: List[str] = field(default_factory=list)  # Items user is viewing
    exclude_item_ids: List[str] = field(default_factory=list)  # Items to exclude
    num_recommendations: int = 10
    
    # Context
    session_id: Optional[str] = None
    device_type: Optional[str] = None
    
    # Filtering
    category_filter: Optional[str] = None
    price_range: Optional[tuple] = None
    
    # Diversification
    diversity_factor: float = 0.0  # 0 = no diversity, 1 = max diversity


@dataclass
class RecommendationResponse:
    """Response containing recommendations."""
    user_id: str
    recommended_items: List[str]
    scores: List[float]
    
    # Metadata
    model_version: str = "1.0"
    latency_ms: float = 0.0
    retrieval_source: str = "two_tower"  # or "fallback", "cached"
    
    # For debugging/explainability
    candidate_count: int = 0
    explanation: Optional[Dict[str, Any]] = None