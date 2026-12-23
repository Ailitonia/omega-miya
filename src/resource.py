"""
@Author         : Ailitonia
@Date           : 2022/04/05 3:27
@FileName       : resource.py
@Project        : nonebot2_miya
@Description    : 本地资源文件模块
@GitHub         : https://github.com/Ailitonia
@Software       : PyCharm
"""

import abc
import hashlib
import io
import shutil
from collections.abc import Buffer, Callable, Generator, Iterable
from contextlib import AbstractAsyncContextManager, AbstractContextManager, asynccontextmanager, contextmanager
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import (
    IO,
    TYPE_CHECKING,
    Any,
    ClassVar,
    Concatenate,
    Literal,
    NoReturn,
    Self,
    final,
    overload,
)
from uuid import uuid4

import aiofiles
from pathvalidate import is_valid_filename, sanitize_filename

from src.exception import LocalResourceException

if TYPE_CHECKING:
    from io import FileIO, TextIOWrapper

    from aiofiles.threadpool.binary import AsyncFileIO
    from aiofiles.threadpool.text import AsyncTextIOWrapper


# ------------------------------------------------------------------ #
# 本地资源相关异常
# ------------------------------------------------------------------ #


@final
class ResourceNotFolderError(LocalResourceException):
    """Resource 实例不是文件夹"""

    @property
    def message(self) -> str:
        return f'{self.path.as_posix()!r} is not a directory, or directory {self.path.as_posix()!r} is not exists'

    def __repr__(self) -> str:
        return f'{self.__class__.__name__}(path={self.path.as_posix()!r}, message={self.message})'


@final
class ResourceNotFileError(LocalResourceException):
    """Resource 实例不是文件"""

    @property
    def message(self) -> str:
        return f'{self.path.as_posix()!r} is not a file, or file {self.path.as_posix()!r} is not exists'

    def __repr__(self) -> str:
        return f'{self.__class__.__name__}(path={self.path.as_posix()!r}, message={self.message})'


@final
class ResourcePathOutOfRootError(LocalResourceException):
    """拼接后的路径超出资源根目录限制(路径穿越)"""

    def __init__(self, path: str | Path, root: str | Path):
        super().__init__(path)
        self.root = Path(root) if isinstance(root, str) else root

    @property
    def message(self) -> str:
        return f'{self.path.as_posix()!r} is outside of the resource root {self.root.as_posix()!r}'

    def __repr__(self) -> str:
        return (
            f'{self.__class__.__name__}(path={self.path.as_posix()!r}, '
            f'root={self.root.as_posix()!r}, message={self.message})'
        )


# ------------------------------------------------------------------ #
# 本地资源路径定义
# ------------------------------------------------------------------ #


__ROOT_PATH: Path = Path(__file__).resolve().parent.parent
"""项目根目录"""
_LOG_FOLDER: Path = __ROOT_PATH.joinpath('log')
"""日志文件路径"""
_STATIC_RESOURCE_FOLDER: Path = __ROOT_PATH.joinpath('static')
"""静态资源文件路径"""
_DATA_RESOURCE_FOLDER: Path = __ROOT_PATH.joinpath('.data')
"""运行时产生的需要持久保存的数据文件路径"""
_TEMPORARY_RESOURCE_FOLDER: Path = __ROOT_PATH.joinpath('.tmp')
"""运行时产生的的可随时清理的缓存/临时文件路径"""

# ------------------------------------------------------------------ #
# 规范文件名定义及相关方法
# ------------------------------------------------------------------ #


_FILE_NAME_MAX_LENGTH: int = 255
"""文件名 UTF-8 字节长度上限"""
_FILE_NAME_KEPT_SUFFIX_MAX_LENGTH: int = 16
"""扩展名保留 UTF-8 字节长度上限(含前导点, 原始扩展名变化时截断为 前缀+'~'+短哈希 形式)"""
_FILE_NAME_HASH_SUFFIX_LENGTH: int = 8
"""清洗变更/超长截断时追加的确定性短哈希后缀长度"""


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8', errors='namereplace')).hexdigest()


def _short_hash(value: str) -> str:
    return _sha256_hex(value)[:_FILE_NAME_HASH_SUFFIX_LENGTH]


def _is_valid_filename(filename: str, *, max_len: int = _FILE_NAME_MAX_LENGTH) -> bool:
    normalized = filename.encode('utf-8', errors='replace').decode('utf-8')
    return normalized == filename and is_valid_filename(filename, max_len=max_len)


def _sanitize_filename(filename: str, *, max_len: int = _FILE_NAME_MAX_LENGTH) -> str:
    # pathvalidate 内部使用严格 UTF-8 编码, 先替换孤立代理字符以保证任意 str 均可处理
    normalized = filename.encode('utf-8', errors='replace').decode('utf-8')
    sanitized = sanitize_filename(normalized, max_len=max_len, validate_after_sanitize=False)
    if sanitized and not _is_valid_filename(sanitized, max_len=max_len):
        # 清理前导空白等字符后可能新形成保留名或尾部点/空白, 需再次清理
        sanitized = sanitize_filename(sanitized, max_len=max_len, validate_after_sanitize=False)
    return sanitized


def _truncate_utf8(value: str, max_length: int) -> str:
    """按 UTF-8 字节数截断字符串, 丢弃末尾不完整的字符"""
    return value.encode('utf-8')[:max_length].decode('utf-8', errors='ignore')


def custom_sanitize_filename(filename: str, *, max_length: int = _FILE_NAME_MAX_LENGTH) -> str:
    """清理并返回确定性合法文件名(仅接受 str 输入)

    合法原始值原样返回; 清理变更或超限时保留短扩展名并追加原始值的确定性短哈希,
    结果不超过 max_length UTF-8 字节, 同一输入结果确定且再次清理不变;
    max_length 默认 255, 允许 64~255
    """
    if not isinstance(filename, str):
        raise ValueError(f'filename 必须为 str 类型, 而不是 {type(filename).__name__} 类型')
    if not isinstance(max_length, int) or not 64 <= max_length <= _FILE_NAME_MAX_LENGTH:
        raise ValueError(f'max_length 必须为 64~{_FILE_NAME_MAX_LENGTH} 之间的 int, 而不是 {max_length!r}')

    # 剥离尾部空白与点混合序列
    stripped = filename.rstrip('. ')
    if not stripped:
        # 原始值无可用内容, 回退为原始值的确定性哈希文件名
        return _sha256_hex(filename)
    if _is_valid_filename(filename, max_len=max_length):
        return filename

    # 在最后一个点处切分基名与后缀(前导点名字无后缀), 后缀保留前导点
    if (dot_index := stripped.rfind('.')) > 0:
        raw_stem, raw_suffix = stripped[:dot_index], stripped[dot_index:]
    else:
        raw_stem, raw_suffix = stripped, ''

    stem = _sanitize_filename(raw_stem)
    suffix = _sanitize_filename(raw_suffix)

    # 未改变原始值且验证通过原样返回
    if (cleaned := f'{stem}{suffix}') == filename and _is_valid_filename(cleaned, max_len=max_length):
        return cleaned

    # 清洗改变了原始值或超出长度上限时, 按 UTF-8 字节预算截断基名并追加确定性短哈希后缀,
    # 保留合法短扩展名, 避免不同原始值碰撞到同一文件名
    if suffix != raw_suffix or len(suffix.encode('utf-8')) > _FILE_NAME_KEPT_SUFFIX_MAX_LENGTH:
        suffix = _sanitize_filename(raw_suffix, max_len=_FILE_NAME_KEPT_SUFFIX_MAX_LENGTH)
        suffix_prefix = _truncate_utf8(
            suffix, _FILE_NAME_KEPT_SUFFIX_MAX_LENGTH - _FILE_NAME_HASH_SUFFIX_LENGTH - 1,
        )
        suffix = f'{suffix_prefix}~{_short_hash(raw_suffix)}'

    stem_budget = max_length - 1 - _FILE_NAME_HASH_SUFFIX_LENGTH - len(suffix.encode('utf-8'))
    stem = _sanitize_filename(_truncate_utf8(stem, stem_budget))
    return f'{stem}.{_short_hash(filename)}{suffix}'


def custom_sanitize_dirname(dirname: str) -> str:
    """清理并返回确定性合法单层目录名(仅接受 str 输入)

    合法原始值原样返回; 清理变更或超限时追加原始值的确定性短哈希,
    结果不含路径分隔符、不超过 255 UTF-8 字节, 同一输入结果确定且再次清理不变
    """
    if not isinstance(dirname, str):
        raise ValueError(f'dirname 必须为 str 类型, 而不是 {type(dirname).__name__} 类型')

    # 剥离尾部空白与点混合序列
    stripped = dirname.rstrip('. ')
    if not stripped:
        return f'~{_short_hash(dirname)}'
    if _is_valid_filename(dirname):
        return dirname

    # 按单个文件名清理以移除所有路径分隔符
    cleaned = _sanitize_filename(stripped)

    # 未改变原始值且验证通过原样返回
    if cleaned == dirname and _is_valid_filename(cleaned):
        return cleaned

    # 其他情况(空结果/改变原始值)均按 UTF-8 字节预算截断并追加原始值的短哈希
    stem_budget = _FILE_NAME_MAX_LENGTH - 1 - _FILE_NAME_HASH_SUFFIX_LENGTH
    return f'{_truncate_utf8(cleaned, stem_budget)}~{_short_hash(dirname)}'


# ------------------------------------------------------------------ #
# 文件托管协议类
# ------------------------------------------------------------------ #


type HostingPathType = Literal['path', 'url']
"""文件托管路径类型, 'path' 为本地文件路径, 'url' 为 HTTP URL"""


class BaseResourceHostProtocol[RT: 'BaseResource'](abc.ABC):
    """文件托管协议基类"""

    def __init__(self, resource: RT) -> None:
        self._resource = resource

    @abc.abstractmethod
    async def get_hosting_file_path(self, *, ttl_delta: int = 0) -> tuple[HostingPathType, str]:
        """获取文件托管路径, 返回 (路径类型, 路径值) 元组"""
        raise NotImplementedError


# ------------------------------------------------------------------ #
# 本地资源类及其实现
# ------------------------------------------------------------------ #


class BaseResource(abc.ABC):
    """资源文件基类"""

    _CONFINEMENT_ROOT: ClassVar[Path | None] = None
    """非 None 时, 构造与拼接得到的路径必须位于该目录内(含边界)"""
    _host_protocol: ClassVar[type[BaseResourceHostProtocol[Self]] | None] = None
    """已注册的注册文件托管协议"""

    __slots__ = ('path',)
    path: Path

    @abc.abstractmethod
    def __init__(self, *args: str):
        raise NotImplementedError

    def __call__(self, *args: str) -> Self:
        new_obj = self.__class__(str(self.path))
        new_obj.path = self._check_confinement(self.path.joinpath(*args))
        return new_obj

    def __repr__(self) -> str:
        return f'{self.__class__.__name__}(path={self.resolve_path!r})'

    def __str__(self) -> str:
        return self.resolve_path

    # ------------------------------------------------------------------ #
    # 路径校验相关方法
    # ------------------------------------------------------------------ #

    @classmethod
    def _check_confinement(cls, path: Path) -> Path:
        """校验路径未逃出类级 confinement root, 通过时原样返回(不做归一化改写)

        校验在 resolve()(归一化 '..' 并解析符号链接)后的路径上进行,
        可拦截 '..' 向上逃逸与绝对路径参数整体替换 base 两类路径穿越
        """
        root = cls._CONFINEMENT_ROOT
        if root is not None and not path.resolve().is_relative_to(root):
            raise ResourcePathOutOfRootError(path, root)
        return path

    # ------------------------------------------------------------------ #
    # 路径构造相关方法
    # ------------------------------------------------------------------ #

    @classmethod
    def _init_from_path(cls, path: Path) -> Self:
        # 占位构造参数需落在 confinement root 内(如有), path 随后会被整体覆写;
        # 本方法作为内部可信入口, 不对最终 path 做 confinement 校验
        new_obj = cls(str(cls._CONFINEMENT_ROOT or Path.cwd()))
        new_obj.path = path.resolve()
        return new_obj

    def with_name(self, name: str) -> Self:
        """返回一个新的路径并修改 name, 如果原本路径没有 name, ValueError 被抛出

        Path('c:/Downloads/pathlib.tar.gz').with_name('setup.py') -> Path('c:/Downloads/setup.py')
        """
        new_obj = self.__class__(str(self.path))
        new_obj.path = self.path.with_name(name)
        return new_obj

    def with_stem(self, stem: str) -> Self:
        """返回一个带有修改后 stem 的新路径, 如果原路径没有名称, 则会引发 ValueError

        Path('c:/Downloads/draft.txt').with_stem('final') -> Path('c:/Downloads/final.txt')
        Path('c:/Downloads/pathlib.tar.gz').with_stem('lib') -> Path('c:/Downloads/lib.gz')
        """
        new_obj = self.__class__(str(self.path))
        new_obj.path = self.path.with_stem(stem)
        return new_obj

    def with_suffix(self, suffix: str) -> Self:
        """返回一个新的路径并修改 suffix, 如果原本的路径没有后缀, 新的 suffix 则被追加以代替,
        如果 suffix 是空字符串, 则原本的后缀被移除

        Path('c:/Downloads/pathlib.tar.gz').with_suffix('.bz2') -> Path('c:/Downloads/pathlib.tar.bz2')
        Path('README').with_suffix('.txt') -> Path('README.txt')
        Path('README.txt').with_suffix('') -> Path('README')
        """
        new_obj = self.__class__(str(self.path))
        new_obj.path = self.path.with_suffix(suffix)
        return new_obj

    def with_month_subdir_for_dir(self) -> Self:
        """返回一个新的子目录路径, 根据当前年月划分子目录, 不对当前路径进行校验

        Resource('c:/Downloads/').with_month_subdir_for_dir() -> Resource('c:/Downloads/2026-01/')
        """
        new_obj = self.__class__(str(self.path))
        new_obj.path = self.path.joinpath(datetime.now().strftime('%Y-%m'))
        return new_obj

    def with_date_subdir_for_dir(self) -> Self:
        """返回一个新的子目录路径, 根据当前日期划分子目录, 不对当前路径进行校验

        Resource('c:/Downloads/').with_date_subdir_for_dir() -> Resource('c:/Downloads/2026/01/01/')
        """
        new_obj = self.__class__(str(self.path))
        new_obj.path = self.path.joinpath(*datetime.now().strftime('%Y-%m-%d').split('-'))
        return new_obj

    def with_suffix_subdir_for_file(self) -> Self:
        """返回一个新的路径, 根据当前路径 suffix 划分子目录, 不对当前路径进行校验

        Resource('c:/Downloads/foo.pdf').with_suffix_subdir_for_file() -> Resource('c:/Downloads/pdf/foo.pdf')
        """
        new_obj = self.__class__(str(self.path))
        new_parent = self.path.parent.joinpath(self.path.suffix.removeprefix('.'))
        new_obj.path = new_parent.joinpath(self.path.name)
        return new_obj

    # ------------------------------------------------------------------ #
    # 路径检查装饰器
    # ------------------------------------------------------------------ #

    @staticmethod
    def check_directory[**P, R, ST: 'BaseResource'](
            func: Callable[Concatenate[ST, P], R],
    ) -> Callable[Concatenate[ST, P], R]:
        """装饰一个方法, 需要实例 path 为文件夹时才能运行"""

        @wraps(func)
        def _wrapper(self: ST, *args: P.args, **kwargs: P.kwargs) -> R:
            if self.path.exists() and self.path.is_dir():
                return func(self, *args, **kwargs)
            else:
                raise ResourceNotFolderError(self.path)

        return _wrapper

    @staticmethod
    def check_file[**P, R, ST: 'BaseResource'](
            func: Callable[Concatenate[ST, P], R],
    ) -> Callable[Concatenate[ST, P], R]:
        """装饰一个方法, 需要实例 path 为已存在的文件时才能运行"""

        @wraps(func)
        def _wrapper(self: ST, *args: P.args, **kwargs: P.kwargs) -> R:
            if self.path.exists() and self.path.is_file():
                return func(self, *args, **kwargs)
            else:
                raise ResourceNotFileError(self.path)

        return _wrapper

    @staticmethod
    def check_file_or_create[**P, R, ST: 'BaseResource'](
            func: Callable[Concatenate[ST, P], R],
    ) -> Callable[Concatenate[ST, P], R]:
        """装饰一个打开文件的方法, 需要实例 path 为已存在的文件或为可创建的文件时才能运行

        文件不存在时按打开模式区分行为: 读模式('r' 开头)抛出 ResourceNotFileError 异常,
        写模式('w'/'x'/'a' 开头)则自动创建缺失的父目录后执行
        """

        @wraps(func)
        def _wrapper(self: ST, *args: P.args, **kwargs: P.kwargs) -> R:
            if self.path.exists() and self.path.is_file():
                return func(self, *args, **kwargs)
            elif not self.path.exists():
                mode = args[0] if args else kwargs.get('mode', 'r')
                if str(mode).startswith('r'):
                    raise ResourceNotFileError(self.path)
                if not self.path.parent.exists():
                    Path.mkdir(self.path.parent, parents=True)
                return func(self, *args, **kwargs)
            else:
                raise ResourceNotFileError(self.path)

        return _wrapper

    def ensure_parent_path(self, *, exist_ok: bool = False) -> None:
        """检查父路径并确保其存在"""
        if not self.path.parent.exists():
            Path.mkdir(self.path.parent, parents=True, exist_ok=exist_ok)

    # ------------------------------------------------------------------ #
    # 路径属性相关方法
    # ------------------------------------------------------------------ #

    @property
    def name(self) -> str:
        """一个表示最后路径组件的字符串, 排除了驱动器与根目录, 如果存在的话"""
        return self.path.name

    @property
    def suffix(self) -> str:
        """路径目标最终组件的文件扩展名(如果有)

        'my/library/setup.py' -> '.py'
        'my/library.tar.gz' -> .gz'
        'my/library' -> ''
        """
        return self.path.suffix

    @property
    def stem(self) -> str:
        """最后一个路径组件, 除去后缀

        'my/library.tar.gz' -> 'library.tar'
        'my/library.tar' -> 'library'
        'my/library' -> 'library'
        """
        return self.path.stem

    @property
    def is_exist(self) -> bool:
        """路径目标文件/文件夹是否存在"""
        return self.path.exists()

    @property
    def is_file(self) -> bool:
        """路径目标是否为文件且存在"""
        return self.is_exist and self.path.is_file()

    @property
    def is_dir(self) -> bool:
        """路径目标是否为文件夹且存在"""
        return self.is_exist and self.path.is_dir()

    def raise_not_file(self) -> NoReturn | None:
        """路径目标不是文件或不存在时抛出 ResourceNotFileError 异常"""
        if not self.is_file:
            raise ResourceNotFileError(self.path)

    def raise_not_dir(self) -> NoReturn | None:
        """路径目标不是文件夹或不存在时抛出 ResourceNotFolderError 异常"""
        if not self.is_dir:
            raise ResourceNotFolderError(self.path)

    @property
    def parent(self) -> Self:
        """返回逻辑父路径"""
        return self._init_from_path(path=self.path.parent)

    @property
    def resolve_path(self) -> str:
        """将路径绝对化, 解析任何符号链接"""
        return self.path.resolve().as_posix()

    @property
    @check_file
    def file_uri(self) -> str:
        """将路径表示为 file URI"""
        return self.path.resolve().as_uri()

    @property
    @check_file
    def file_size(self) -> int:
        """获取路径对应的文件大小(以字节为单位）"""
        return self.path.stat().st_size

    # ------------------------------------------------------------------ #
    # 文件读写相关方法
    # ------------------------------------------------------------------ #

    @overload
    def open(
            self,
            mode: Literal['r', 'w', 'x', 'a', 'r+', 'w+', 'x+', 'a+'],
            encoding: str | None = None,
            **kwargs
    ) -> AbstractContextManager['TextIOWrapper']:
        ...

    @overload
    def open(
            self,
            mode: Literal['rb', 'wb', 'xb', 'ab', 'rb+', 'wb+', 'xb+', 'ab+'],
            encoding: str | None = None,
            **kwargs
    ) -> AbstractContextManager['FileIO']:
        ...

    @contextmanager
    @check_file_or_create
    def open(self, mode, encoding: str | None = None, **kwargs) -> Generator[IO, Any, None]:
        """返回文件 handle"""
        if 'b' not in mode:
            encoding = io.text_encoding(encoding)
        with self.path.open(mode=mode, encoding=encoding, **kwargs) as _fh:
            yield _fh

    @overload
    def async_open(
            self,
            mode: Literal['r', 'w', 'x', 'a', 'r+', 'w+', 'x+', 'a+'],
            encoding: str | None = None,
            **kwargs
    ) -> AbstractAsyncContextManager['AsyncTextIOWrapper']:
        ...

    @overload
    def async_open(
            self,
            mode: Literal['rb', 'wb', 'xb', 'ab', 'rb+', 'wb+', 'xb+', 'ab+'],
            encoding: str | None = None,
            **kwargs
    ) -> AbstractAsyncContextManager['AsyncFileIO']:
        ...

    @asynccontextmanager
    @check_file_or_create
    async def async_open(self, mode, encoding: str | None = None, **kwargs):
        """返回文件 async handle"""
        if 'b' not in mode:
            encoding = io.text_encoding(encoding)
        async with aiofiles.open(file=self.path, mode=mode, encoding=encoding, **kwargs) as _afh:
            yield _afh

    async def read_text(self, *, encoding: str | None = None, **kwargs) -> str:
        """以文本模式只读打开并读取文件内容后关闭退出"""
        encoding = io.text_encoding(encoding)
        async with self.async_open(mode='r', encoding=encoding, **kwargs) as af:
            return await af.read()

    async def read_bytes(self, **kwargs) -> bytes:
        """以二进制模式只读打开并读取文件内容后关闭退出"""
        async with self.async_open(mode='rb', **kwargs) as af:
            return await af.read()

    async def safe_write_text(self, content: str, *, encoding: str | None = None, **kwargs) -> None:
        """向文件安全写入文本内容, 先写临时文件再原子替换, 避免写入中断残留截断文件, 写入失败时清理临时文件"""
        encoding = io.text_encoding(encoding)
        tmp_file = self.with_name(f'{self.name}.{uuid4().hex}.tmp')
        try:
            async with tmp_file.async_open('w', encoding=encoding, **kwargs) as af:
                await af.write(content)
            tmp_file.replace(self.path)
        finally:
            tmp_file.remove(missing_ok=True)

    async def safe_write_text_lines(self, lines: Iterable[str], *, encoding: str | None = None, **kwargs) -> None:
        """向文件安全写入多行文本内容, 先写临时文件再原子替换, 避免写入中断残留截断文件, 写入失败时清理临时文件"""
        encoding = io.text_encoding(encoding)
        tmp_file = self.with_name(f'{self.name}.{uuid4().hex}.tmp')
        try:
            async with tmp_file.async_open('w', encoding=encoding, **kwargs) as af:
                await af.writelines(lines)
            tmp_file.replace(self.path)
        finally:
            tmp_file.remove(missing_ok=True)

    async def safe_write_bytes(self, content: Buffer, **kwargs) -> None:
        """向文件安全写入二进制数据, 先写临时文件再原子替换, 避免写入中断残留截断文件, 写入失败时清理临时文件"""
        tmp_file = self.with_name(f'{self.name}.{uuid4().hex}.tmp')
        view = memoryview(content)
        try:
            async with tmp_file.async_open('wb', **kwargs) as af:
                await af.write(view)
            tmp_file.replace(self.path)
        finally:
            tmp_file.remove(missing_ok=True)

    # ------------------------------------------------------------------ #
    # 目录及文件操作相关方法
    # ------------------------------------------------------------------ #

    @check_directory
    def list_all_files(self) -> list[Self]:
        """遍历文件夹内所有文件并返回文件列表"""
        file_list = []
        for dir_path, _, file_names in self.path.walk():
            if file_names:
                for file_name in file_names:
                    file_list.append(self._init_from_path(dir_path.joinpath(file_name)))
        return file_list

    @check_directory
    def list_current_files(self) -> list[Self]:
        """遍历文件夹内所有文件并返回文件列表(不包含子目录)"""
        file_list = []
        for file_path in self.path.iterdir():
            file = self._init_from_path(file_path)
            if file.is_file:
                file_list.append(file)
        return file_list

    @check_directory
    def iter_all_files(self) -> Generator[Self, Any, None]:
        """遍历文件夹内所有文件"""
        for dir_path, _, file_names in self.path.walk():
            if file_names:
                for file_name in file_names:
                    yield self._init_from_path(dir_path.joinpath(file_name))

    @check_directory
    def iter_current_files(self) -> Generator[Self, Any, None]:
        """遍历文件夹内所有文件(不包含子目录)"""
        for file_path in self.path.iterdir():
            file = self._init_from_path(file_path)
            if file.is_file:
                yield file

    @check_file
    def copy(self, target: str | Path, *, follow_symlinks: bool = True) -> Self:
        """将此文件复制到给定的 target, 并返回一个新的指向 target 的实例

        尽量保留所有元数据, 如果 target 指定了一个已存在的文件, 则它将被替换,
        如果 target 指定了一个目录, 文件将使用原文件的基准文件名拷贝到 target 中;
        当 follow_symlinks 为 False, 并且此文件为符号链接时,
        会尝试将来自此符号链接的所有元数据拷贝到新创建的 target 符号链接;
        目标路径可能为绝对或相对路径, 相对路径将被解读为相对于当前工作目录, 而不是相对于 Path 对象的目录;
        目标文件父目录缺失时将自动创建;
        目标路径超出 confinement root 时抛出 ResourcePathOutOfRootError 异常(仅限 _CONFINEMENT_ROOT 非 None 的资源类);
        本方法为同步方法, 应当避免对大文件使用从而造成阻塞
        """
        target_path = self._check_confinement(Path(target))
        if not target_path.parent.exists():
            Path.mkdir(target_path.parent, parents=True)
        new_obj = self.__class__(str(self.path))
        new_obj.path = Path(shutil.copy2(self.path, target_path, follow_symlinks=follow_symlinks))
        return new_obj

    @check_directory
    def copytree(self, target: str | Path, *, dirs_exist_ok: bool = True) -> Self:
        """将此目录递归地复制到给定的 target, 并返回一个新的指向 target 的实例

        尽量保留目录的权限和时间和文件元数据, 所需的中间目录默认也将被创建,
        会将源目录树中的符号链接的内容和元数据拷贝到新目录树;
        dirs_exist_ok 默认为 True, 将会覆盖已存在的目录;
        目标路径超出 confinement root 时抛出 ResourcePathOutOfRootError 异常(仅限 _CONFINEMENT_ROOT 非 None 的资源类);
        本方法为同步方法, 应当避免对含有大量文件的目录使用从而造成阻塞
        """
        target_path = self._check_confinement(Path(target))
        new_obj = self.__class__(str(self.path))
        new_obj.path = Path(shutil.copytree(
            self.path,
            target_path,
            symlinks=False,
            copy_function=shutil.copy2,
            dirs_exist_ok=dirs_exist_ok,
        ))
        return new_obj

    @check_file
    def replace(self, target: str | Path) -> Self:
        """将此文件重命名为/移动到给定的 target, 并返回一个新的指向 target 的实例

        如果 target 指向一个现有文件, 则它将被无条件地替换;
        目标路径可能为绝对或相对路径, 相对路径将被解读为相对于当前工作目录, 而不是相对于 Path 对象的目录;
        目标路径超出 confinement root 时抛出 ResourcePathOutOfRootError 异常(仅限 _CONFINEMENT_ROOT 非 None 的资源类)
        """
        target_path = self._check_confinement(Path(target))
        new_obj = self.__class__(str(self.path))
        new_obj.path = self.path.replace(target_path)
        return new_obj

    def remove(self, *, missing_ok=True) -> None:
        """移除此文件或符号链接

        路径存在但不是文件时抛出 ResourceNotFileError 异常, 路径不存在时按 missing_ok 语义处理
        """
        if self.path.exists() and not self.path.is_file():
            raise ResourceNotFileError(self.path)
        self.path.unlink(missing_ok=missing_ok)

    def rmtree(self, *, ignore_errors: bool = True) -> None:
        """递归地删除完整的目录树, 此目标不能是一个目录的符号链接

        ignore_errors 默认为 True, 将会忽略删除失败导致的错误;
        路径存在但不是目录时抛出 ResourceNotFolderError 异常, 路径不存在时按 ignore_errors 语义处理
        """
        if self.path.exists() and not self.path.is_dir():
            raise ResourceNotFolderError(self.path)
        shutil.rmtree(self.path, ignore_errors=ignore_errors)

    # ------------------------------------------------------------------ #
    # 文件托管协议相关方法
    # ------------------------------------------------------------------ #

    @classmethod
    def register_host_protocol(
            cls,
            protocol: type[BaseResourceHostProtocol[Self]],
    ) -> None:
        """注册文件托管协议"""
        if cls._host_protocol is not None:
            raise RuntimeError(f'host protocol already registered: {cls._host_protocol!r}')
        if not issubclass(protocol, BaseResourceHostProtocol):
            raise TypeError(f'protocol must be a subclass of BaseResourceHostProtocol, not {protocol!r}')
        cls._host_protocol = protocol

    @classmethod
    def unregister_host_protocol(cls) -> None:
        """注销已注册的文件托管协议, 未注册时为空操作"""
        cls._host_protocol = None

    @check_file
    async def get_hosting_path(self, *, ttl_delta: int = 0) -> tuple[HostingPathType, str]:
        """获取文件托管路径, 已注册文件托管服务时返回 (url, 文件 URL), 未启用时返回 (path, 文件本地路径)"""
        if self._host_protocol is None:
            return 'path', self.resolve_path
        else:
            return await self._host_protocol(self).get_hosting_file_path(ttl_delta=ttl_delta)


class AnyResource(BaseResource):
    """任意位置资源文件"""

    def __init__(self, path: str | Path, /, *args: str):
        self.path = Path(path).joinpath(*args)


class LogFileResource(BaseResource):
    """日志文件"""

    _CONFINEMENT_ROOT: ClassVar[Path | None] = _LOG_FOLDER.resolve()

    def __init__(self, *args: str):
        self.timestamp = datetime.now()
        self.path = _LOG_FOLDER.joinpath(self.timestamp.strftime('%Y-%m'))

    @property
    def debug(self) -> Path:
        return self(f'{self.timestamp.strftime('%Y%m%d-%H%M%S')}-DEBUG.log').path

    @property
    def info(self) -> Path:
        return self(f'{self.timestamp.strftime('%Y%m%d-%H%M%S')}-INFO.log').path

    @property
    def warning(self) -> Path:
        return self(f'{self.timestamp.strftime('%Y%m%d-%H%M%S')}-WARNING.log').path

    @property
    def error(self) -> Path:
        return self(f'{self.timestamp.strftime('%Y%m%d-%H%M%S')}-ERROR.log').path


class StaticResource(BaseResource):
    """静态资源文件"""

    _CONFINEMENT_ROOT: ClassVar[Path | None] = _STATIC_RESOURCE_FOLDER.resolve()

    def __init__(self, *args: str):
        self.path = self._check_confinement(_STATIC_RESOURCE_FOLDER.joinpath(*args))


class DataResource(BaseResource):
    """运行时产生的需要持久保存的数据文件"""

    _CONFINEMENT_ROOT: ClassVar[Path | None] = _DATA_RESOURCE_FOLDER.resolve()

    def __init__(self, *args: str):
        self.path = self._check_confinement(_DATA_RESOURCE_FOLDER.joinpath(*args))


class TemporaryResource(BaseResource):
    """运行时产生的的可随时清理的缓存/临时文件"""

    _CONFINEMENT_ROOT: ClassVar[Path | None] = _TEMPORARY_RESOURCE_FOLDER.resolve()

    def __init__(self, *args: str):
        self.path = self._check_confinement(_TEMPORARY_RESOURCE_FOLDER.joinpath(*args))


__all__ = [
    'AnyResource',
    'BaseResource',
    'BaseResourceHostProtocol',
    'DataResource',
    'HostingPathType',
    'LogFileResource',
    'StaticResource',
    'TemporaryResource',
    'ResourceNotFolderError',
    'ResourceNotFileError',
    'ResourcePathOutOfRootError',
    'custom_sanitize_filename',
    'custom_sanitize_dirname',
]
