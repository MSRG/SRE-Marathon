"""
Training Configuration
"""

# Model Configuration
USER_FEATURE_DIM = 32
ITEM_FEATURE_DIM = 32
EMBEDDING_DIM = 64

# Training Configuration
BATCH_SIZE = 256
LEARNING_RATE = 0.001
NUM_EPOCHS = 10

# Data Configuration
TRAIN_DATA_PATH = "./data/train.csv"
VAL_DATA_PATH = "./data/val.csv"

# Model Save Path
MODEL_SAVE_PATH = "./models/saved/two_tower_model.pkl"