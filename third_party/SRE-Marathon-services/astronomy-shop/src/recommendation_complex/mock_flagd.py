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
