class ProxyError(Exception):
    pass

class InvalidRequestError(ProxyError):
    def __init__(self, status=400):
        self.status = status
