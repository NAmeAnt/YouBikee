import logging
import os

class SystemLogger:
    _instance = None

    @staticmethod
    def get_logger():
        if SystemLogger._instance is None:
            SystemLogger()
        return SystemLogger._instance

    def __init__(self):
        if SystemLogger._instance is not None:
            raise Exception("This class is a singleton!")
        else:
            # Create logs directory if not exists
            log_dir = os.path.join(os.getcwd(), "data", "logs")
            if not os.path.exists(log_dir):
                os.makedirs(log_dir)
                
            logging.basicConfig(
                level=logging.INFO,
                format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
                handlers=[
                    logging.FileHandler(os.path.join(log_dir, "system.log"), encoding='utf-8'),
                    logging.StreamHandler()
                ]
            )
            SystemLogger._instance = logging.getLogger("UBikeSystem")
