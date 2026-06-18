import logging

def get_logger():
    logger = logging.getLogger("Proxy")
    if not logger.handlers:
        logging.basicConfig(level=logging.INFO)
    return logger
