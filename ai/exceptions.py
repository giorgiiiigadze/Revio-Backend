SOURCE_EVIDENCE_ERROR = 'AI returned knowledge without valid source evidence. Please retry.'


class ProcessingError(Exception):
    def __init__(self, message, status_code=422):
        super().__init__(message)
        self.status_code = status_code


class GenerationError(ProcessingError):
    pass
