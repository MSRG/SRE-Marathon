"""
Two-Tower Neural Network Model for Recommendations.

The two-tower architecture consists of:
1. User Tower: Encodes user features into a dense embedding
2. Item Tower: Encodes item features into a dense embedding

The similarity between user and item embeddings determines relevance.

Also includes an optional NumPy-only inference for lightweight deployments.

"""
import numpy as np
from typing import List, Dict, Optional, Tuple
import logging
import json
from pathlib import Path

logger = logging.getLogger(__name__)

# Try to import PyTorch, fall back to NumPy-only mode
try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    TORCH_AVAILABLE = True
except ImportError:
    TORCH_AVAILABLE = False
    logger.warning("PyTorch not available, using NumPy-only inference mode")


class NumpyTwoTowerModel:
    """
    NumPy-only implementation of the two-tower model for lightweight inference.
    Uses pre-computed or randomly initialized weights.
    """
    
    def __init__(
        self,
        user_embedding_dim: int = 128,
        item_embedding_dim: int = 128,
        user_feature_dim: int = 8,
        item_feature_dim: int = 9,
        num_users: int = 100000,
        num_items: int = 1000000,
        num_categories: int = 100,
        num_brands: int = 1000
    ):
        self.user_embedding_dim = user_embedding_dim
        self.item_embedding_dim = item_embedding_dim
        
        # Initialize random embeddings and weights
        np.random.seed(42)  # For reproducibility
        
        # User tower weights
        self.user_id_embeddings = np.random.randn(num_users, 64).astype(np.float32) * 0.01
        self.user_category_embeddings = np.random.randn(num_categories, 32).astype(np.float32) * 0.01
        
        # User MLP weights (simplified: single layer projection)
        user_input_dim = user_feature_dim + 64 + 32
        self.user_projection = np.random.randn(user_input_dim, user_embedding_dim).astype(np.float32) * 0.01
        self.user_bias = np.zeros(user_embedding_dim, dtype=np.float32)
        
        # Item tower weights
        self.item_id_embeddings = np.random.randn(num_items, 64).astype(np.float32) * 0.01
        self.item_category_embeddings = np.random.randn(num_categories, 32).astype(np.float32) * 0.01
        self.item_brand_embeddings = np.random.randn(num_brands, 32).astype(np.float32) * 0.01
        
        # Item MLP weights
        item_input_dim = item_feature_dim + 64 + 32 + 32
        self.item_projection = np.random.randn(item_input_dim, item_embedding_dim).astype(np.float32) * 0.01
        self.item_bias = np.zeros(item_embedding_dim, dtype=np.float32)
    
    def _relu(self, x: np.ndarray) -> np.ndarray:
        return np.maximum(0, x)
    
    def _normalize(self, x: np.ndarray) -> np.ndarray:
        norm = np.linalg.norm(x, axis=-1, keepdims=True)
        return x / np.maximum(norm, 1e-8)
    
    def get_user_embedding(
        self,
        user_features: np.ndarray,
        user_id: int,
        category_id: int
    ) -> np.ndarray:
        """Compute user embedding."""
        # Get embeddings
        user_id_emb = self.user_id_embeddings[user_id % len(self.user_id_embeddings)]
        cat_emb = self.user_category_embeddings[category_id % len(self.user_category_embeddings)]
        
        # Concatenate
        combined = np.concatenate([user_features, user_id_emb, cat_emb])
        
        # Project and normalize
        embedding = self._relu(np.dot(combined, self.user_projection) + self.user_bias)
        embedding = self._normalize(embedding)
        
        return embedding
    
    def get_item_embedding(
        self,
        item_features: np.ndarray,
        item_id: int,
        category_id: int,
        brand_id: int
    ) -> np.ndarray:
        """Compute item embedding."""
        # Get embeddings
        item_id_emb = self.item_id_embeddings[item_id % len(self.item_id_embeddings)]
        cat_emb = self.item_category_embeddings[category_id % len(self.item_category_embeddings)]
        brand_emb = self.item_brand_embeddings[brand_id % len(self.item_brand_embeddings)]
        
        # Concatenate
        combined = np.concatenate([item_features, item_id_emb, cat_emb, brand_emb])
        
        # Project and normalize
        embedding = self._relu(np.dot(combined, self.item_projection) + self.item_bias)
        embedding = self._normalize(embedding)
        
        return embedding
    
    def get_item_embeddings_batch(
        self,
        item_features_list: List[np.ndarray],
        item_ids: List[int],
        category_ids: List[int],
        brand_ids: List[int]
    ) -> np.ndarray:
        """Compute embeddings for multiple items."""
        embeddings = []
        for features, item_id, cat_id, brand_id in zip(
            item_features_list, item_ids, category_ids, brand_ids
        ):
            emb = self.get_item_embedding(features, item_id, cat_id, brand_id)
            embeddings.append(emb)
        return np.array(embeddings)
    
    def compute_scores(
        self,
        user_embedding: np.ndarray,
        item_embeddings: np.ndarray
    ) -> np.ndarray:
        """Compute similarity scores."""
        return np.dot(item_embeddings, user_embedding)


# Keep the original PyTorch classes if available
if TORCH_AVAILABLE:

    class UserTower(nn.Module):
        """
        User tower that encodes user features into a dense embedding.
        """
        def __init__(
            self,
            user_feature_dim: int,
            embedding_dim: int,
            hidden_dims: List[int],
            dropout_rate: float = 0.2,
            num_categories: int = 100,  # For categorical embeddings
            num_user_ids: int = 100000,  # For user ID embeddings
        ):
            super().__init__()
            
            self.embedding_dim = embedding_dim
            
            # User ID embedding (for collaborative filtering signal)
            self.user_id_embedding = nn.Embedding(num_user_ids, 64)
            
            # Category preference embedding
            self.category_embedding = nn.Embedding(num_categories, 32)
            
            # Input dimension includes user features + embeddings
            total_input_dim = user_feature_dim + 64 + 32
            
            # Build MLP layers
            layers = []
            prev_dim = total_input_dim
            
            for hidden_dim in hidden_dims:
                layers.extend([
                    nn.Linear(prev_dim, hidden_dim),
                    nn.BatchNorm1d(hidden_dim),
                    nn.ReLU(),
                    nn.Dropout(dropout_rate)
                ])
                prev_dim = hidden_dim
            
            # Final projection to embedding space
            layers.append(nn.Linear(prev_dim, embedding_dim))
            
            self.mlp = nn.Sequential(*layers)
            
            # Layer for combining recent item embeddings (attention)
            self.item_attention = nn.MultiheadAttention(
                embed_dim=embedding_dim,
                num_heads=4,
                dropout=dropout_rate,
                batch_first=True
            )
            
            # Final layer normalization
            self.layer_norm = nn.LayerNorm(embedding_dim)
            
        def forward(
            self,
            user_features: torch.Tensor,
            user_ids: torch.Tensor,
            category_ids: torch.Tensor,
            recent_item_embeddings: Optional[torch.Tensor] = None
        ) -> torch.Tensor:
            """
            Forward pass for user tower.
            
            Args:
                user_features: Numerical user features [batch_size, user_feature_dim]
                user_ids: User IDs for embedding lookup [batch_size]
                category_ids: Preferred category IDs [batch_size]
                recent_item_embeddings: Embeddings of recently interacted items 
                                        [batch_size, seq_len, embedding_dim]
            
            Returns:
                User embeddings [batch_size, embedding_dim]
            """
            # Get user ID embedding
            user_id_emb = self.user_id_embedding(user_ids)  # [batch_size, 64]
            
            # Get category embedding
            cat_emb = self.category_embedding(category_ids)  # [batch_size, 32]
            
            # Concatenate all features
            combined = torch.cat([user_features, user_id_emb, cat_emb], dim=-1)
            
            # Pass through MLP
            user_embedding = self.mlp(combined)  # [batch_size, embedding_dim]
            
            # If we have recent item embeddings, use attention to aggregate them
            if recent_item_embeddings is not None and recent_item_embeddings.size(1) > 0:
                # Use user embedding as query, recent items as key/value
                query = user_embedding.unsqueeze(1)  # [batch_size, 1, embedding_dim]
                
                attended_items, _ = self.item_attention(
                    query, 
                    recent_item_embeddings, 
                    recent_item_embeddings
                )
                
                # Combine with user embedding
                user_embedding = user_embedding + attended_items.squeeze(1)
            
            # Normalize embedding
            user_embedding = self.layer_norm(user_embedding)
            
            # L2 normalize for cosine similarity
            user_embedding = F.normalize(user_embedding, p=2, dim=-1)
            
            return user_embedding


    class ItemTower(nn.Module):
        """
        Item tower that encodes item features into a dense embedding.
        """
        def __init__(
            self,
            item_feature_dim: int,
            embedding_dim: int,
            hidden_dims: List[int],
            dropout_rate: float = 0.2,
            num_categories: int = 100,
            num_brands: int = 1000,
            num_item_ids: int = 1000000,
            content_embedding_dim: int = 768,  # From text/image encoders
        ):
            super().__init__()
            
            self.embedding_dim = embedding_dim
            
            # Item ID embedding
            self.item_id_embedding = nn.Embedding(num_item_ids, 64)
            
            # Category embedding
            self.category_embedding = nn.Embedding(num_categories, 32)
            
            # Brand embedding
            self.brand_embedding = nn.Embedding(num_brands, 32)
            
            # Content embedding projection
            self.content_projection = nn.Linear(content_embedding_dim, 64)
            
            # Total input dimension
            total_input_dim = item_feature_dim + 64 + 32 + 32 + 64
            
            # Build MLP layers
            layers = []
            prev_dim = total_input_dim
            
            for hidden_dim in hidden_dims:
                layers.extend([
                    nn.Linear(prev_dim, hidden_dim),
                    nn.BatchNorm1d(hidden_dim),
                    nn.ReLU(),
                    nn.Dropout(dropout_rate)
                ])
                prev_dim = hidden_dim
            
            # Final projection
            layers.append(nn.Linear(prev_dim, embedding_dim))
            
            self.mlp = nn.Sequential(*layers)
            
            # Layer normalization
            self.layer_norm = nn.LayerNorm(embedding_dim)
            
        def forward(
            self,
            item_features: torch.Tensor,
            item_ids: torch.Tensor,
            category_ids: torch.Tensor,
            brand_ids: torch.Tensor,
            content_embeddings: Optional[torch.Tensor] = None
        ) -> torch.Tensor:
            """
            Forward pass for item tower.
            
            Args:
                item_features: Numerical item features [batch_size, item_feature_dim]
                item_ids: Item IDs [batch_size]
                category_ids: Category IDs [batch_size]
                brand_ids: Brand IDs [batch_size]
                content_embeddings: Pre-computed content embeddings [batch_size, content_dim]
            
            Returns:
                Item embeddings [batch_size, embedding_dim]
            """
            # Get embeddings
            item_id_emb = self.item_id_embedding(item_ids)
            cat_emb = self.category_embedding(category_ids)
            brand_emb = self.brand_embedding(brand_ids)
            
            # Project content embeddings if available
            if content_embeddings is not None:
                content_emb = self.content_projection(content_embeddings)
            else:
                content_emb = torch.zeros(item_features.size(0), 64, device=item_features.device)
            
            # Concatenate all features
            combined = torch.cat([
                item_features, 
                item_id_emb, 
                cat_emb, 
                brand_emb, 
                content_emb
            ], dim=-1)
            
            # Pass through MLP
            item_embedding = self.mlp(combined)
            
            # Normalize
            item_embedding = self.layer_norm(item_embedding)
            item_embedding = F.normalize(item_embedding, p=2, dim=-1)
            
            return item_embedding


    class TwoTowerModel(nn.Module):
        """
        Complete Two-Tower model combining user and item towers.
        """
        def __init__(self, model_config: ModelConfig = None):
            super().__init__()
            
            self.config = model_config or config.model
            
            # Initialize towers
            self.user_tower = UserTower(
                user_feature_dim=8,  # From UserFeatures.to_feature_vector()
                embedding_dim=self.config.user_embedding_dim,
                hidden_dims=self.config.hidden_dims,
                dropout_rate=self.config.dropout_rate
            )
            
            self.item_tower = ItemTower(
                item_feature_dim=9,  # From ItemFeatures.to_feature_vector()
                embedding_dim=self.config.item_embedding_dim,
                hidden_dims=self.config.hidden_dims,
                dropout_rate=self.config.dropout_rate
            )
            
            self.temperature = self.config.temperature
            
            # Metadata
            self.version = "1.0"
            self.created_at = datetime.utcnow()
            
        def forward(
            self,
            user_features: torch.Tensor,
            user_ids: torch.Tensor,
            user_category_ids: torch.Tensor,
            item_features: torch.Tensor,
            item_ids: torch.Tensor,
            item_category_ids: torch.Tensor,
            item_brand_ids: torch.Tensor,
            recent_item_embeddings: Optional[torch.Tensor] = None,
            content_embeddings: Optional[torch.Tensor] = None
        ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
            """
            Forward pass computing user and item embeddings and their similarity.
            
            Returns:
                Tuple of (user_embedding, item_embedding, similarity_scores)
            """
            # Get user embedding
            user_embedding = self.user_tower(
                user_features,
                user_ids,
                user_category_ids,
                recent_item_embeddings
            )
            
            # Get item embedding
            item_embedding = self.item_tower(
                item_features,
                item_ids,
                item_category_ids,
                item_brand_ids,
                content_embeddings
            )
            
            # Compute similarity (dot product since embeddings are normalized)
            similarity = torch.sum(user_embedding * item_embedding, dim=-1)
            
            return user_embedding, item_embedding, similarity
        
        def get_user_embedding(
            self,
            user_features: torch.Tensor,
            user_ids: torch.Tensor,
            user_category_ids: torch.Tensor,
            recent_item_embeddings: Optional[torch.Tensor] = None
        ) -> torch.Tensor:
            """Get user embedding only (for batch processing)."""
            return self.user_tower(
                user_features,
                user_ids,
                user_category_ids,
                recent_item_embeddings
            )
        
        def get_item_embedding(
            self,
            item_features: torch.Tensor,
            item_ids: torch.Tensor,
            item_category_ids: torch.Tensor,
            item_brand_ids: torch.Tensor,
            content_embeddings: Optional[torch.Tensor] = None
        ) -> torch.Tensor:
            """Get item embedding only (for indexing)."""
            return self.item_tower(
                item_features,
                item_ids,
                item_category_ids,
                item_brand_ids,
                content_embeddings
            )
        
        def compute_loss(
            self,
            user_embeddings: torch.Tensor,
            positive_item_embeddings: torch.Tensor,
            negative_item_embeddings: torch.Tensor,
            sample_weights: Optional[torch.Tensor] = None
        ) -> torch.Tensor:
            """
            Compute contrastive loss with in-batch negatives.
            
            Args:
                user_embeddings: [batch_size, embedding_dim]
                positive_item_embeddings: [batch_size, embedding_dim]
                negative_item_embeddings: [batch_size, num_negatives, embedding_dim]
                sample_weights: Optional weights for each sample
            """
            batch_size = user_embeddings.size(0)
            
            # Positive scores
            positive_scores = torch.sum(
                user_embeddings * positive_item_embeddings, dim=-1
            ) / self.temperature  # [batch_size]
            
            # Negative scores
            # user_embeddings: [batch_size, 1, embedding_dim]
            # negative_item_embeddings: [batch_size, num_negatives, embedding_dim]
            negative_scores = torch.bmm(
                negative_item_embeddings,
                user_embeddings.unsqueeze(-1)
            ).squeeze(-1) / self.temperature  # [batch_size, num_negatives]
            
            # In-batch negatives: use all other positives as negatives
            in_batch_scores = torch.mm(
                user_embeddings,
                positive_item_embeddings.t()
            ) / self.temperature  # [batch_size, batch_size]
            
            # Mask out the diagonal (positive pairs)
            mask = torch.eye(batch_size, device=user_embeddings.device).bool()
            in_batch_scores = in_batch_scores.masked_fill(mask, float('-inf'))
            
            # Combine all negative scores
            all_negative_scores = torch.cat([
                negative_scores,
                in_batch_scores
            ], dim=-1)  # [batch_size, num_negatives + batch_size]
            
            # Compute log-softmax loss
            all_scores = torch.cat([
                positive_scores.unsqueeze(-1),
                all_negative_scores
            ], dim=-1)  # [batch_size, 1 + num_negatives + batch_size]
            
            # Cross entropy loss (first position is positive)
            labels = torch.zeros(batch_size, dtype=torch.long, device=user_embeddings.device)
            loss = F.cross_entropy(all_scores, labels, reduction='none')
            
            # Apply sample weights if provided
            if sample_weights is not None:
                loss = loss * sample_weights
            
            return loss.mean()


    class RecommendationDataset(Dataset):
        """Dataset for training the two-tower model."""
        
        def __init__(
            self,
            training_samples: List[TrainingSample],
            user_features_dict: Dict[str, UserFeatures],
            item_features_dict: Dict[str, ItemFeatures],
            user_id_mapping: Dict[str, int],
            item_id_mapping: Dict[str, int],
            category_mapping: Dict[str, int],
            brand_mapping: Dict[str, int],
            num_negatives: int = 5
        ):
            self.samples = training_samples
            self.user_features = user_features_dict
            self.item_features = item_features_dict
            self.user_id_mapping = user_id_mapping
            self.item_id_mapping = item_id_mapping
            self.category_mapping = category_mapping
            self.brand_mapping = brand_mapping
            self.num_negatives = num_negatives
            
            # All item IDs for negative sampling
            self.all_item_ids = list(item_id_mapping.keys())
            
        def __len__(self):
            return len(self.samples)
        
        def __getitem__(self, idx) -> Dict[str, torch.Tensor]:
            sample = self.samples[idx]
            
            # Get user features
            user_feat = self.user_features.get(
                sample.user_id,
                UserFeatures(user_id=sample.user_id)
            )
            
            # Get positive item features
            pos_item_feat = self.item_features.get(
                sample.positive_item_id,
                ItemFeatures(item_id=sample.positive_item_id)
            )
            
            # Get negative items
            if sample.negative_item_ids:
                neg_item_ids = sample.negative_item_ids[:self.num_negatives]
            else:
                # Random negative sampling
                neg_item_ids = np.random.choice(
                    self.all_item_ids,
                    size=self.num_negatives,
                    replace=False
                ).tolist()
            
            neg_item_feats = [
                self.item_features.get(item_id, ItemFeatures(item_id=item_id))
                for item_id in neg_item_ids
            ]
            
            return {
                'user_features': torch.tensor(user_feat.to_feature_vector(), dtype=torch.float32),
                'user_id': torch.tensor(self.user_id_mapping.get(sample.user_id, 0), dtype=torch.long),
                'user_category_id': torch.tensor(
                    self.category_mapping.get(user_feat.preferred_categories[0] if user_feat.preferred_categories else '', 0),
                    dtype=torch.long
                ),
                'positive_item_features': torch.tensor(pos_item_feat.to_feature_vector(), dtype=torch.float32),
                'positive_item_id': torch.tensor(
                    self.item_id_mapping.get(sample.positive_item_id, 0),
                    dtype=torch.long
                ),
                'positive_category_id': torch.tensor(
                    self.category_mapping.get(pos_item_feat.category, 0),
                    dtype=torch.long
                ),
                'positive_brand_id': torch.tensor(
                    self.brand_mapping.get(pos_item_feat.brand, 0),
                    dtype=torch.long
                ),
                'negative_item_features': torch.stack([
                    torch.tensor(f.to_feature_vector(), dtype=torch.float32)
                    for f in neg_item_feats
                ]),
                'negative_item_ids': torch.tensor([
                    self.item_id_mapping.get(item_id, 0)
                    for item_id in neg_item_ids
                ], dtype=torch.long),
                'negative_category_ids': torch.tensor([
                    self.category_mapping.get(f.category, 0)
                    for f in neg_item_feats
                ], dtype=torch.long),
                'negative_brand_ids': torch.tensor([
                    self.brand_mapping.get(f.brand, 0)
                    for f in neg_item_feats
                ], dtype=torch.long),
                'sample_weight': torch.tensor(sample.sample_weight, dtype=torch.float32)
            }


class TwoTowerModelManager:
    """
    Model manager that works with either PyTorch or NumPy backend.
    """
    
    def __init__(
        self,
        model_path: Optional[str] = None,
        device: str = 'cpu',
        use_numpy_only: bool = False
    ):
        self.device = device
        self.use_numpy = use_numpy_only or not TORCH_AVAILABLE
        
        # Mappings
        self.user_id_mapping: Dict[str, int] = {}
        self.item_id_mapping: Dict[str, int] = {}
        self.category_mapping: Dict[str, int] = {}
        self.brand_mapping: Dict[str, int] = {}
        
        if self.use_numpy:
            logger.info("Using NumPy-only inference mode")
            self.numpy_model = NumpyTwoTowerModel()
            self.model = None
        else:
            logger.info("Using PyTorch inference mode")
            self.numpy_model = None
            if model_path and Path(model_path).exists():
                self.load_model(model_path)
            else:
                self.model = TwoTowerModel()
                self.model.eval()
    
    def get_user_embedding(self, user_features) -> np.ndarray:
        """Get embedding for a user."""
        from schemas import UserFeatures
        
        if isinstance(user_features, UserFeatures):
            features_array = np.array(user_features.to_feature_vector(), dtype=np.float32)
            user_id = self.user_id_mapping.get(user_features.user_id, 0)
            category_id = self.category_mapping.get(
                user_features.preferred_categories[0] if user_features.preferred_categories else '',
                0
            )
        else:
            features_array = user_features
            user_id = 0
            category_id = 0
        
        if self.use_numpy:
            return self.numpy_model.get_user_embedding(features_array, user_id, category_id)
        else:
            # PyTorch path
            import torch
            self.model.eval()
            with torch.no_grad():
                user_feat_tensor = torch.tensor(features_array).unsqueeze(0)
                user_id_tensor = torch.tensor([user_id])
                cat_tensor = torch.tensor([category_id])
                embedding = self.model.get_user_embedding(
                    user_feat_tensor, user_id_tensor, cat_tensor
                )
                return embedding.numpy().flatten()
    
    def get_item_embeddings_batch(self, item_features_list) -> np.ndarray:
        """Get embeddings for multiple items."""
        from schemas import ItemFeatures
        
        features_arrays = []
        item_ids = []
        category_ids = []
        brand_ids = []
        
        for item_feat in item_features_list:
            if isinstance(item_feat, ItemFeatures):
                features_arrays.append(
                    np.array(item_feat.to_feature_vector(), dtype=np.float32)
                )
                item_ids.append(self.item_id_mapping.get(item_feat.item_id, 0))
                category_ids.append(self.category_mapping.get(item_feat.category, 0))
                brand_ids.append(self.brand_mapping.get(item_feat.brand, 0))
            else:
                features_arrays.append(item_feat)
                item_ids.append(0)
                category_ids.append(0)
                brand_ids.append(0)
        
        if self.use_numpy:
            return self.numpy_model.get_item_embeddings_batch(
                features_arrays, item_ids, category_ids, brand_ids
            )
        else:
            # PyTorch path
            import torch
            self.model.eval()
            with torch.no_grad():
                item_features = torch.stack([
                    torch.tensor(f, dtype=torch.float32) for f in features_arrays
                ])
                item_id_tensor = torch.tensor(item_ids)
                cat_tensor = torch.tensor(category_ids)
                brand_tensor = torch.tensor(brand_ids)
                embeddings = self.model.get_item_embedding(
                    item_features, item_id_tensor, cat_tensor, brand_tensor
                )
                return embeddings.numpy()
    
    def compute_scores(
        self,
        user_embedding: np.ndarray,
        item_embeddings: np.ndarray
    ) -> np.ndarray:
        """Compute similarity scores."""
        if self.use_numpy:
            return self.numpy_model.compute_scores(user_embedding, item_embeddings)
        else:
            return np.dot(item_embeddings, user_embedding)
    
    def save_model(self, path: str):
        """Save model to disk."""
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        
        if self.use_numpy:
            # Save NumPy weights
            np.savez(
                path,
                user_id_embeddings=self.numpy_model.user_id_embeddings,
                user_category_embeddings=self.numpy_model.user_category_embeddings,
                user_projection=self.numpy_model.user_projection,
                user_bias=self.numpy_model.user_bias,
                item_id_embeddings=self.numpy_model.item_id_embeddings,
                item_category_embeddings=self.numpy_model.item_category_embeddings,
                item_brand_embeddings=self.numpy_model.item_brand_embeddings,
                item_projection=self.numpy_model.item_projection,
                item_bias=self.numpy_model.item_bias
            )
            
            # Save mappings separately
            mappings_path = path.replace('.npz', '_mappings.json').replace('.pt', '_mappings.json')
            with open(mappings_path, 'w') as f:
                json.dump({
                    'user_id_mapping': self.user_id_mapping,
                    'item_id_mapping': self.item_id_mapping,
                    'category_mapping': self.category_mapping,
                    'brand_mapping': self.brand_mapping
                }, f)
        else:
            import torch
            checkpoint = {
                'model_state_dict': self.model.state_dict(),
                'user_id_mapping': self.user_id_mapping,
                'item_id_mapping': self.item_id_mapping,
                'category_mapping': self.category_mapping,
                'brand_mapping': self.brand_mapping
            }
            torch.save(checkpoint, path)
    
    def load_model(self, path: str):
        """Load model from disk."""
        if self.use_numpy:
            data = np.load(path)
            self.numpy_model.user_id_embeddings = data['user_id_embeddings']
            self.numpy_model.user_category_embeddings = data['user_category_embeddings']
            self.numpy_model.user_projection = data['user_projection']
            self.numpy_model.user_bias = data['user_bias']
            self.numpy_model.item_id_embeddings = data['item_id_embeddings']
            self.numpy_model.item_category_embeddings = data['item_category_embeddings']
            self.numpy_model.item_brand_embeddings = data['item_brand_embeddings']
            self.numpy_model.item_projection = data['item_projection']
            self.numpy_model.item_bias = data['item_bias']
            
            mappings_path = path.replace('.npz', '_mappings.json').replace('.pt', '_mappings.json')
            if Path(mappings_path).exists():
                with open(mappings_path) as f:
                    mappings = json.load(f)
                    self.user_id_mapping = mappings.get('user_id_mapping', {})
                    self.item_id_mapping = mappings.get('item_id_mapping', {})
                    self.category_mapping = mappings.get('category_mapping', {})
                    self.brand_mapping = mappings.get('brand_mapping', {})
        else:
            import torch
            checkpoint = torch.load(path, map_location=self.device)
            self.model = TwoTowerModel()
            self.model.load_state_dict(checkpoint['model_state_dict'])
            self.model.eval()
            self.user_id_mapping = checkpoint.get('user_id_mapping', {})
            self.item_id_mapping = checkpoint.get('item_id_mapping', {})
            self.category_mapping = checkpoint.get('category_mapping', {})
            self.brand_mapping = checkpoint.get('brand_mapping', {})