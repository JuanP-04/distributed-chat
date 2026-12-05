class ApiError(Exception):
    def __init__(self, status_code: int, error: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.error = error
        self.message = message


class ValidationError(ApiError):
    def __init__(self, message: str):
        super().__init__(400, "bad_request", message)


class ForbiddenError(ApiError):
    def __init__(self, message: str):
        super().__init__(403, "forbidden", message)


class NotFoundError(ApiError):
    def __init__(self, message: str):
        super().__init__(404, "not_found", message)


class UnprocessableError(ApiError):
    def __init__(self, message: str):
        super().__init__(422, "unprocessable", message)