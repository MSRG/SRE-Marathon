"""
Personalized Ranking Service.

Takes candidates from vector retrieval and re-ranks them using:
- Two-tower similarity scores
- User-item feature interactions
- Business rules and diversity
"""
import time
from typing import List, Dict, Optional, Tuple, Any
import numpy as np
from datetime import datetime

from config import RankingConfig, config
from schemas import (
    UserFeatures, 
    ItemFeatures, 
    RecommendationRequest, 
    RecommendationResponse
)
from two_tower_model import TwoTowerModelManager
from feature_store import FeatureStore
from logger import ComponentLogger

logger = ComponentLogger('ranking')


class RankingScorer:
    """
    Computes ranking scores for candidate items.
    """
    
    def __init__(
        self,
        model_manager: TwoTowerModelManager,
        feature_store: FeatureStore
    ):
        self.model_manager = model_manager
        self.feature_store = feature_store
        
        logger.info("RankingScorer initialized")
    
    def score_candidates(
        self,
        user_id: str,
        user_embedding: np.ndarray,
        candidate_ids: List[str],
        candidate_scores: List[float]
    ) -> List[Tuple[str, float]]:
        """
        Score candidate items for a user.
        """
        start_time = time.perf_counter()
        
        if not candidate_ids:
            logger.warning(
                "No candidates to score",
                user_id=user_id
            )
            return []
        
        logger.debug(
            "Scoring candidates",
            user_id=user_id,
            num_candidates=len(candidate_ids)
        )
        
        # Get item features
        item_features_dict = self.feature_store.get_item_features_batch(candidate_ids)
        
        logger.debug(
            "Retrieved item features",
            requested=len(candidate_ids),
            found=len(item_features_dict)
        )
        
        # Get item embeddings and compute similarity scores
        item_embeddings = []
        valid_candidates = []
        retrieval_scores = []
        
        for item_id, retrieval_score in zip(candidate_ids, candidate_scores):
            # Try to get precomputed embedding
            embedding = self.feature_store.get_item_embedding(item_id)
            
            if embedding is not None:
                item_embeddings.append(embedding)
                valid_candidates.append(item_id)
                retrieval_scores.append(retrieval_score)
            else:
                # Compute on the fly if needed
                item_feat = item_features_dict.get(item_id)
                if item_feat:
                    try:
                        embedding = self.model_manager.get_item_embeddings_batch([item_feat])[0]
                        item_embeddings.append(embedding)
                        valid_candidates.append(item_id)
                        retrieval_scores.append(retrieval_score)
                    except Exception as e:
                        logger.warning(
                            "Failed to compute embedding for item",
                            item_id=item_id,
                            error=str(e)
                        )
        
        if not valid_candidates:
            logger.warning(
                "No valid candidates after embedding lookup",
                user_id=user_id,
                original_count=len(candidate_ids)
            )
            return []
        
        # Stack embeddings
        item_embeddings = np.array(item_embeddings)
        
        # Compute similarity scores
        similarity_scores = self.model_manager.compute_scores(user_embedding, item_embeddings)
        
        # Combine retrieval and similarity scores
        alpha = 0.7  # Weight for model score
        final_scores = alpha * similarity_scores + (1 - alpha) * np.array(retrieval_scores)
        
        # Apply feature-based boosting
        boosted_scores = self._apply_feature_boosts(
            user_id,
            valid_candidates,
            final_scores,
            item_features_dict
        )
        
        # Sort by score
        scored_items = list(zip(valid_candidates, boosted_scores))
        scored_items.sort(key=lambda x: x[1], reverse=True)
        
        latency_ms = (time.perf_counter() - start_time) * 1000
        logger.debug(
            "Candidate scoring complete",
            user_id=user_id,
            candidates_scored=len(scored_items),
            top_score=round(scored_items[0][1], 4) if scored_items else 0,
            latency_ms=round(latency_ms, 2)
        )
        
        return scored_items
    
    def _apply_feature_boosts(
        self,
        user_id: str,
        item_ids: List[str],
        base_scores: np.ndarray,
        item_features_dict: Dict[str, ItemFeatures]
    ) -> np.ndarray:
        """Apply feature-based score adjustments."""
        boosted = base_scores.copy()
        
        # Get user features
        user_features = self.feature_store.get_user_features(user_id)
        if not user_features:
            return boosted
        
        boost_applied = 0
        for i, item_id in enumerate(item_ids):
            item_feat = item_features_dict.get(item_id)
            if not item_feat:
                continue
            
            boost = 0.0
            
            # Category preference boost
            if item_feat.category in user_features.preferred_categories:
                boost += 0.1
            
            # Price range boost
            if user_features.preferred_price_range:
                min_price, max_price = user_features.preferred_price_range
                if min_price <= item_feat.price <= max_price:
                    boost += 0.05
            
            # Trending boost
            if item_feat.is_trending:
                boost += 0.05
            
            # New item boost
            if item_feat.is_new:
                boost += 0.02
            
            # High rating boost
            if item_feat.avg_rating >= 4.5 and item_feat.num_ratings >= 10:
                boost += 0.03
            
            # Discount boost
            if item_feat.discount_percentage > 0.2:
                boost += 0.02
            
            if boost > 0:
                boost_applied += 1
            
            boosted[i] += boost
        
        logger.debug(
            "Feature boosts applied",
            items_boosted=boost_applied,
            total_items=len(item_ids)
        )
        
        return boosted


class DiversityReranker:
    """
    Re-ranks items to improve diversity while maintaining relevance.
    Uses Maximal Marginal Relevance (MMR) algorithm.
    """
    
    def __init__(self, diversity_weight: float = 0.3):
        self.diversity_weight = diversity_weight
        logger.info(
            "DiversityReranker initialized",
            diversity_weight=diversity_weight
        )
    
    def rerank(
        self,
        scored_items: List[Tuple[str, float]],
        item_features: Dict[str, ItemFeatures],
        num_results: int
    ) -> List[Tuple[str, float]]:
        """
        Re-rank items using MMR for diversity.
        """
        if len(scored_items) <= num_results or self.diversity_weight == 0:
            return scored_items[:num_results]
        
        start_time = time.perf_counter()
        
        items = [x[0] for x in scored_items]
        scores = np.array([x[1] for x in scored_items])
        
        # Normalize scores
        if scores.max() > scores.min():
            norm_scores = (scores - scores.min()) / (scores.max() - scores.min())
        else:
            norm_scores = np.ones_like(scores)
        
        # MMR selection
        selected = []
        selected_categories = set()
        selected_brands = set()
        remaining = set(range(len(items)))
        
        while len(selected) < num_results and remaining:
            best_idx = None
            best_mmr = float('-inf')
            
            for idx in remaining:
                item_id = items[idx]
                item_feat = item_features.get(item_id)
                
                relevance = norm_scores[idx]
                
                diversity = 1.0
                if item_feat:
                    if item_feat.category in selected_categories:
                        diversity -= 0.5
                    if item_feat.brand in selected_brands:
                        diversity -= 0.3
                
                mmr = (1 - self.diversity_weight) * relevance + self.diversity_weight * diversity
                
                if mmr > best_mmr:
                    best_mmr = mmr
                    best_idx = idx
            
            if best_idx is not None:
                selected.append(best_idx)
                remaining.remove(best_idx)
                
                item_feat = item_features.get(items[best_idx])
                if item_feat:
                    selected_categories.add(item_feat.category)
                    selected_brands.add(item_feat.brand)
        
        result = [(items[i], scores[i]) for i in selected]
        
        latency_ms = (time.perf_counter() - start_time) * 1000
        logger.debug(
            "Diversity reranking complete",
            input_count=len(scored_items),
            output_count=len(result),
            unique_categories=len(selected_categories),
            unique_brands=len(selected_brands),
            latency_ms=round(latency_ms, 2)
        )
        
        return result


class RankingService:
    """
    Main ranking service that orchestrates the ranking pipeline.
    """
    
    def __init__(
        self,
        model_manager: TwoTowerModelManager,
        feature_store: FeatureStore,
        ranking_config: RankingConfig = None
    ):
        self.config = ranking_config or config.ranking
        self.model_manager = model_manager
        self.feature_store = feature_store
        
        self.scorer = RankingScorer(model_manager, feature_store)
        self.diversity_reranker = DiversityReranker(diversity_weight=0.3)
        
        logger.info(
            "RankingService initialized",
            num_final_recommendations=self.config.num_final_recommendations
        )
    
    def rank(
        self,
        request: RecommendationRequest,
        user_embedding: np.ndarray,
        candidate_ids: List[str],
        candidate_scores: List[float]
    ) -> RecommendationResponse:
        """
        Rank candidates for a recommendation request.
        """
        start_time = time.perf_counter()
        
        logger.debug(
            "Starting ranking",
            user_id=request.user_id,
            num_candidates=len(candidate_ids),
            diversity_factor=request.diversity_factor
        )
        
        # Score candidates
        scored_items = self.scorer.score_candidates(
            request.user_id,
            user_embedding,
            candidate_ids,
            candidate_scores
        )
        
        if not scored_items:
            logger.warning(
                "No scored items, returning empty response",
                user_id=request.user_id
            )
            return RecommendationResponse(
                user_id=request.user_id,
                recommended_items=[],
                scores=[],
                retrieval_source="empty"
            )
        
        # Get item features for diversity
        item_features = self.feature_store.get_item_features_batch(
            [x[0] for x in scored_items]
        )
        
        # Apply diversity re-ranking
        if request.diversity_factor > 0:
            self.diversity_reranker.diversity_weight = request.diversity_factor
            scored_items = self.diversity_reranker.rerank(
                scored_items,
                item_features,
                request.num_recommendations
            )
        else:
            scored_items = scored_items[:request.num_recommendations]
        
        latency_ms = (time.perf_counter() - start_time) * 1000
        
        response = RecommendationResponse(
            user_id=request.user_id,
            recommended_items=[x[0] for x in scored_items],
            scores=[float(x[1]) for x in scored_items],
            latency_ms=latency_ms,
            candidate_count=len(candidate_ids),
            retrieval_source="two_tower"
        )
        
        logger.info(
            "Ranking complete",
            user_id=request.user_id,
            candidates=len(candidate_ids),
            recommendations=len(response.recommended_items),
            latency_ms=round(latency_ms, 2)
        )
        
        return response
    
    def get_popular_fallback(
        self,
        request: RecommendationRequest
    ) -> RecommendationResponse:
        """
        Get popular items as fallback recommendations.
        """
        logger.info(
            "Using popular items fallback",
            user_id=request.user_id,
            category_filter=request.category_filter
        )
        
        start_time = time.perf_counter()
        
        popular_items = self.feature_store.get_popular_items(
            category=request.category_filter,
            limit=request.num_recommendations * 2
        )
        
        # Filter excluded items
        if request.exclude_item_ids:
            exclude_set = set(request.exclude_item_ids)
            popular_items = [x for x in popular_items if x not in exclude_set]
        
        popular_items = popular_items[:request.num_recommendations]
        
        latency_ms = (time.perf_counter() - start_time) * 1000
        
        logger.info(
            "Popular fallback complete",
            user_id=request.user_id,
            recommendations=len(popular_items),
            latency_ms=round(latency_ms, 2)
        )
        
        return RecommendationResponse(
            user_id=request.user_id,
            recommended_items=popular_items,
            scores=[1.0 - i * 0.01 for i in range(len(popular_items))],
            latency_ms=latency_ms,
            retrieval_source="fallback"
        )