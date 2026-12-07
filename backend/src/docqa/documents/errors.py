"""文档业务错误，供接口和后台任务按需处理。"""


class DocumentError(Exception):
    pass


class ResourceNotFound(DocumentError):
    pass


class UploadConflict(DocumentError):
    pass


class IndexNotReady(DocumentError):
    pass


class FileTooLarge(DocumentError):
    pass


class UnsupportedFormat(DocumentError):
    pass


class InvalidDocument(DocumentError):
    pass
