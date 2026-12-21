"""
Training pipeline for the two-tower model.

Supports:
- Batch training from historical data
- Online learning from streaming data
- Model evaluation and validation
- Model checkpointing and versioning
"""
import os
import logging
import time
from datetime import datetime
from typing import List, Dict, Optional, Tuple, Any
from pathlib import Path
import json

import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import DataLoader
import numpy as np

from config import ModelConfig, config
from schemas import TrainingSample, UserFeatures, ItemFeatures
from two_tower_model import (
    TwoTowerModel,
    TwoTowerModelManager,
    RecommendationDataset
)
from data_collector import DataCollector, DataPipeline
from feature_store import FeatureStore
from vector_db import VectorDatabase

logger = logging.getLogger(__name__)


class TrainingMetrics:
    """Track training metrics."""
    
    def __init__(self):
        self.train_losses: List[float] = []
        self.val_losses: List[float] = []
        self.epochs: List[int] = []
        self.learning_rates: List[float] = []
        self.eval_metrics: List[Dict[str, float]] = []
        self.training_time_seconds: float = 0.0
    
    def log_epoch(
        self,
        epoch: int,
        train_loss: float,
        val_loss: float,
        lr: float,
        eval_metrics: Optional[Dict[str, float]] = None
    ):
        self.epochs.append(epoch)
        self.train_losses.append(train_loss)
        self.val_losses.append(val_loss)
        self.learning_rates.append(lr)
        if eval_metrics:
            self.eval_metrics.append(eval_metrics)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'train_losses': self.train_losses,
            'val_losses': self.val_losses,
            'epochs': self.epochs,
            'learning_rates': self.learning_rates,
            'eval_metrics': self.eval_metrics,
            'training_time_seconds': self.training_time_seconds
        }


class ModelEvaluator:
    """Evaluate model performance."""
    
    def __init__(self, model: TwoTowerModel, device: torch.device):
        self.model = model
        self.device = device
    
    @torch.no_grad()
    def evaluate(
        self,
        dataloader: DataLoader,
        k_values: List[int] = [5, 10, 20]
    ) -> Dict[str, float]:
        """
        Evaluate model on a dataset.
        
        Returns metrics:
        - Loss
        - Recall@K
        - NDCG@K
        - MRR
        """
        self.model.eval()
        
        total_loss = 0.0
        num_batches = 0
        
        all_positive_ranks = []
        
        for batch in dataloader:
            # Move to device
            batch = {k: v.to(self.device) if isinstance(v, torch.Tensor) else v 
                     for k, v in batch.items()}
            
            # Get embeddings
            user_embeddings = self.model.get_user_embedding(
                batch['user_features'],
                batch['user_id'],
                batch['user_category_id']
            )
            
            positive_embeddings = self.model.get_item_embedding(
                batch['positive_item_features'],
                batch['positive_item_id'],
                batch['positive_category_id'],
                batch['positive_brand_id']
            )
            
            # Get negative embeddings
            batch_size, num_neg, feat_dim = batch['negative_item_features'].shape
            neg_features = batch['negative_item_features'].view(-1, feat_dim)
            neg_ids = batch['negative_item_ids'].view(-1)
            neg_cats = batch['negative_category_ids'].view(-1)
            neg_brands = batch['negative_brand_ids'].view(-1)
            
            negative_embeddings = self.model.get_item_embedding(
                neg_features, neg_ids, neg_cats, neg_brands
            ).view(batch_size, num_neg, -1)
            
            # Compute loss
            loss = self.model.compute_loss(
                user_embeddings,
                positive_embeddings,
                negative_embeddings
            )
            
            total_loss += loss.item()
            num_batches += 1
            
            # Compute ranks for metrics
            positive_scores = torch.sum(
                user_embeddings * positive_embeddings, dim=-1
            )  # [batch_size]
            
            negative_scores = torch.bmm(
                negative_embeddings,
                user_embeddings.unsqueeze(-1)
            ).squeeze(-1)  # [batch_size, num_neg]
            
            # Rank of positive item
            ranks = (negative_scores > positive_scores.unsqueeze(-1)).sum(dim=-1) + 1
            all_positive_ranks.extend(ranks.cpu().numpy().tolist())
        
        # Compute metrics
        avg_loss = total_loss / max(num_batches, 1)
        ranks = np.array(all_positive_ranks)
        
        metrics = {'loss': avg_loss}
        
        # Recall@K
        for k in k_values:
            recall_at_k = np.mean(ranks <= k)
            metrics[f'recall@{k}'] = recall_at_k
        
        # NDCG@K
        for k in k_values:
            dcg = np.where(ranks <= k, 1.0 / np.log2(ranks + 1), 0.0)
            ndcg_at_k = np.mean(dcg)
            metrics[f'ndcg@{k}'] = ndcg_at_k
        
        # MRR
        mrr = np.mean(1.0 / ranks)
        metrics['mrr'] = mrr
        
        return metrics


class TwoTowerTrainer:
    """
    Trainer for the two-tower model.
    """
    
    def __init__(
        self,
        model_config: ModelConfig = None,
        device: str = 'cuda',
        checkpoint_dir: str = './checkpoints'
    ):
        self.config = model_config or config.model
        self.device = torch.device(device if torch.cuda.is_available() else 'cpu')
        self.checkpoint_dir = Path(checkpoint_dir)
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        
        self.model: Optional[TwoTowerModel] = None
        self.optimizer: Optional[optim.Optimizer] = None
        self.scheduler: Optional[optim.lr_scheduler._LRScheduler] = None
        
        self.metrics = TrainingMetrics()
        self.best_val_loss = float('inf')
        
        logger.info(f"Trainer initialized on device: {self.device}")
    
    def prepare_data(
        self,
        data_collector: DataCollector
    ) -> Tuple[DataLoader, DataLoader, DataLoader]:
        """
        Prepare data loaders from data collector.
        """
        # Get data pipeline
        pipeline = DataPipeline(data_collector)
        
        # Get train/val/test splits
        train_samples, val_samples, test_samples = pipeline.prepare_training_data()
        
        # Get feature dictionaries
        user_features, item_features = pipeline.get_feature_dicts()
        
        # Get ID mappings
        user_id_map, item_id_map, category_map, brand_map = pipeline.create_id_mappings()
        
        # Store mappings for later
        self.user_id_mapping = user_id_map
        self.item_id_mapping = item_id_map
        self.category_mapping = category_map
        self.brand_mapping = brand_map
        self.user_features = user_features
        self.item_features = item_features
        
        # Create datasets
        train_dataset = RecommendationDataset(
            train_samples, user_features, item_features,
            user_id_map, item_id_map, category_map, brand_map,
            num_negatives=5
        )
        
        val_dataset = RecommendationDataset(
            val_samples, user_features, item_features,
            user_id_map, item_id_map, category_map, brand_map,
            num_negatives=5
        )
        
        test_dataset = RecommendationDataset(
            test_samples, user_features, item_features,
            user_id_map, item_id_map, category_map, brand_map,
            num_negatives=5
        )
        
        # Create data loaders
        train_loader = DataLoader(
            train_dataset,
            batch_size=self.config.batch_size,
            shuffle=True,
            num_workers=4,
            pin_memory=True
        )
        
        val_loader = DataLoader(
            val_dataset,
            batch_size=self.config.batch_size,
            shuffle=False,
            num_workers=2
        )
        
        test_loader = DataLoader(
            test_dataset,
            batch_size=self.config.batch_size,
            shuffle=False,
            num_workers=2
        )
        
        logger.info(
            f"Data prepared: train={len(train_dataset)}, "
            f"val={len(val_dataset)}, test={len(test_dataset)}"
        )
        
        return train_loader, val_loader, test_loader
    
    def initialize_model(self):
        """Initialize model, optimizer, and scheduler."""
        self.model = TwoTowerModel(self.config).to(self.device)
        
        self.optimizer = optim.Adam(
            self.model.parameters(),
            lr=self.config.learning_rate,
            weight_decay=1e-5
        )
        
        self.scheduler = optim.lr_scheduler.ReduceLROnPlateau(
            self.optimizer,
            mode='min',
            factor=0.5,
            patience=2,
            verbose=True
        )
        
        self.evaluator = ModelEvaluator(self.model, self.device)
        
        logger.info(f"Model initialized with {sum(p.numel() for p in self.model.parameters())} parameters")
    
    def train_epoch(self, dataloader: DataLoader) -> float:
        """Train for one epoch."""
        self.model.train()
        total_loss = 0.0
        num_batches = 0
        
        for batch in dataloader:
            # Move to device
            batch = {k: v.to(self.device) if isinstance(v, torch.Tensor) else v 
                     for k, v in batch.items()}
            
            # Zero gradients
            self.optimizer.zero_grad()
            
            # Get user embeddings
            user_embeddings = self.model.get_user_embedding(
                batch['user_features'],
                batch['user_id'],
                batch['user_category_id']
            )
            
            # Get positive item embeddings
            positive_embeddings = self.model.get_item_embedding(
                batch['positive_item_features'],
                batch['positive_item_id'],
                batch['positive_category_id'],
                batch['positive_brand_id']
            )
            
            # Get negative item embeddings
            batch_size, num_neg, feat_dim = batch['negative_item_features'].shape
            neg_features = batch['negative_item_features'].view(-1, feat_dim)
            neg_ids = batch['negative_item_ids'].view(-1)
            neg_cats = batch['negative_category_ids'].view(-1)
            neg_brands = batch['negative_brand_ids'].view(-1)
            
            negative_embeddings = self.model.get_item_embedding(
                neg_features, neg_ids, neg_cats, neg_brands
            ).view(batch_size, num_neg, -1)
            
            # Compute loss
            loss = self.model.compute_loss(
                user_embeddings,
                positive_embeddings,
                negative_embeddings,
                batch.get('sample_weight')
            )
            
            # Backward pass
            loss.backward()
            
            # Gradient clipping
            torch.nn.utils.clip_grad_norm_(self.model.parameters(), max_norm=1.0)
            
            # Update weights
            self.optimizer.step()
            
            total_loss += loss.item()
            num_batches += 1
        
        return total_loss / max(num_batches, 1)
    
    def train(
        self,
        train_loader: DataLoader,
        val_loader: DataLoader,
        num_epochs: Optional[int] = None
    ):
        """
        Full training loop.
        """
        num_epochs = num_epochs or self.config.num_epochs
        start_time = time.time()
        
        logger.info(f"Starting training for {num_epochs} epochs")
        
        for epoch in range(num_epochs):
            epoch_start = time.time()
            
            # Train
            train_loss = self.train_epoch(train_loader)
            
            # Evaluate
            val_metrics = self.evaluator.evaluate(val_loader)
            val_loss = val_metrics['loss']
            
            # Update scheduler
            self.scheduler.step(val_loss)
            
            # Log metrics
            current_lr = self.optimizer.param_groups[0]['lr']
            self.metrics.log_epoch(epoch, train_loss, val_loss, current_lr, val_metrics)
            
            epoch_time = time.time() - epoch_start
            
            logger.info(
                f"Epoch {epoch + 1}/{num_epochs} - "
                f"Train Loss: {train_loss:.4f}, Val Loss: {val_loss:.4f}, "
                f"Recall@10: {val_metrics.get('recall@10', 0):.4f}, "
                f"MRR: {val_metrics.get('mrr', 0):.4f}, "
                f"Time: {epoch_time:.1f}s"
            )
            
            # Save best model
            if val_loss < self.best_val_loss:
                self.best_val_loss = val_loss
                self.save_checkpoint('best_model.pt')
                logger.info("Saved best model checkpoint")
            
            # Save periodic checkpoint
            if (epoch + 1) % 5 == 0:
                self.save_checkpoint(f'checkpoint_epoch_{epoch + 1}.pt')
        
        self.metrics.training_time_seconds = time.time() - start_time
        logger.info(f"Training completed in {self.metrics.training_time_seconds:.1f}s")
    
    def save_checkpoint(self, filename: str):
        """Save model checkpoint."""
        path = self.checkpoint_dir / filename
        
        checkpoint = {
            'model_state_dict': self.model.state_dict(),
            'optimizer_state_dict': self.optimizer.state_dict(),
            'scheduler_state_dict': self.scheduler.state_dict(),
            'config': self.config,
            'metrics': self.metrics.to_dict(),
            'best_val_loss': self.best_val_loss,
            'user_id_mapping': self.user_id_mapping,
            'item_id_mapping': self.item_id_mapping,
            'category_mapping': self.category_mapping,
            'brand_mapping': self.brand_mapping,
            'version': self.model.version,
            'created_at': datetime.utcnow().isoformat()
        }
        
        torch.save(checkpoint, path)
    
    def load_checkpoint(self, filename: str):
        """Load model checkpoint."""
        path = self.checkpoint_dir / filename
        checkpoint = torch.load(path, map_location=self.device)
        
        self.model.load_state_dict(checkpoint['model_state_dict'])
        self.optimizer.load_state_dict(checkpoint['optimizer_state_dict'])
        self.scheduler.load_state_dict(checkpoint['scheduler_state_dict'])
        self.best_val_loss = checkpoint.get('best_val_loss', float('inf'))
        
        self.user_id_mapping = checkpoint.get('user_id_mapping', {})
        self.item_id_mapping = checkpoint.get('item_id_mapping', {})
        self.category_mapping = checkpoint.get('category_mapping', {})
        self.brand_mapping = checkpoint.get('brand_mapping', {})
    
    def export_for_serving(self, output_path: str) -> TwoTowerModelManager:
        """Export model for serving."""
        manager = TwoTowerModelManager(device=str(self.device))
        manager.model = self.model
        manager.user_id_mapping = self.user_id_mapping
        manager.item_id_mapping = self.item_id_mapping
        manager.category_mapping = self.category_mapping
        manager.brand_mapping = self.brand_mapping
        
        manager.save_model(output_path)
        
        return manager


class EmbeddingIndexer:
    """
    Indexes item embeddings into the vector database.
    """
    
    def __init__(
        self,
        model_manager: TwoTowerModelManager,
        vector_db: VectorDatabase,
        feature_store: FeatureStore
    ):
        self.model_manager = model_manager
        self.vector_db = vector_db
        self.feature_store = feature_store
    
    def index_all_items(
        self,
        item_features_dict: Dict[str, ItemFeatures],
        batch_size: int = 1000
    ):
        """
        Compute and index embeddings for all items.
        """
        item_ids = list(item_features_dict.keys())
        total_items = len(item_ids)
        
        logger.info(f"Indexing {total_items} items...")
        
        for i in range(0, total_items, batch_size):
            batch_ids = item_ids[i:i + batch_size]
            batch_features = [item_features_dict[iid] for iid in batch_ids]
            
            # Compute embeddings
            embeddings = self.model_manager.get_item_embeddings_batch(batch_features)
            
            # Prepare metadata
            metadata = [
                {
                    'category': f.category,
                    'price': f.price,
                    'popularity_score': f.total_views + f.total_purchases * 10
                }
                for f in batch_features
            ]
            
            # Index in vector database
            self.vector_db.index_items(batch_ids, embeddings, metadata)
            
            # Store embeddings in feature store
            for item_id, embedding in zip(batch_ids, embeddings):
                self.feature_store.set_item_embedding(item_id, embedding.tolist())
            
            logger.info(f"Indexed {min(i + batch_size, total_items)}/{total_items} items")
        
        logger.info("Indexing complete")


def run_training_pipeline(
    num_synthetic_interactions: int = 100000,
    num_epochs: int = 10,
    output_model_path: str = './models/two_tower_model.pt'
):
    """
    Run the complete training pipeline.
    """
    logger.info("Starting training pipeline...")
    
    # Initialize data collector
    data_collector = DataCollector()
    
    # Bootstrap with synthetic data
    data_collector.bootstrap_with_synthetic_data(num_synthetic_interactions)
    
    # Initialize trainer
    trainer = TwoTowerTrainer()
    
    # Prepare data
    train_loader, val_loader, test_loader = trainer.prepare_data(data_collector)
    
    # Initialize model
    trainer.initialize_model()
    
    # Train
    trainer.train(train_loader, val_loader, num_epochs=num_epochs)
    
    # Final evaluation
    test_metrics = trainer.evaluator.evaluate(test_loader)
    logger.info(f"Test metrics: {test_metrics}")
    
    # Export model
    model_manager = trainer.export_for_serving(output_model_path)
    
    # Index items
    feature_store = FeatureStore()
    vector_db = VectorDatabase()
    
    indexer = EmbeddingIndexer(model_manager, vector_db, feature_store)
    indexer.index_all_items(data_collector.get_synthetic_items())
    
    logger.info("Training pipeline complete")
    
    return model_manager, data_collector


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    run_training_pipeline()