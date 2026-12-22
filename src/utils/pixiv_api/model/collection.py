"""
@Author         : Ailitonia
@Date           : 2026/12/2 17:54
@FileName       : collection
@Project        : omega-miya
@Description    : Pixiv Collection (珍藏册) Model
@GitHub         : https://github.com/Ailitonia
@Software       : PyCharm
"""

from pydantic import Field

from src.compat import AnyHttpUrlStr as AnyHttpUrl
from .base_model import BaseArtworkData, BaseCollectionData, BasePixivModel, BaseUserData


class _TagTranslationItem(BasePixivModel):
    en: str = Field(default_factory=str)
    ko: str = Field(default_factory=str)
    zh: str = Field(default_factory=str)
    zh_tw: str = Field(default_factory=str)
    th: str = Field(default_factory=str)
    ms: str = Field(default_factory=str)
    romaji: str = Field(default_factory=str)


class _IllustUrls(BasePixivModel):
    type_250x250: AnyHttpUrl = Field(alias='250x250')
    type_360x360: AnyHttpUrl = Field(alias='360x360')
    type_540x540: AnyHttpUrl = Field(alias='540x540')
    type_1200x1200: AnyHttpUrl = Field(alias='1200x1200')


class _IllustItem(BaseArtworkData):
    isUnlisted: bool
    isMasked: bool
    visibilityScope: int
    url: AnyHttpUrl
    urls: _IllustUrls
    createDate: str
    updateDate: str


class _CollectionItem(BaseCollectionData):
    language: str
    visibilityScope: int
    commentOff: bool
    isSpoiler: bool
    bookmarkCount: int
    viewCount: int
    citedDataHash: str
    publishedDateTime: str


class _Thumbnails(BasePixivModel):
    illust: list[_IllustItem] = Field(default_factory=list)
    collection: list[_CollectionItem] = Field(default_factory=list)


class _TagItem(BasePixivModel):
    tag: str
    locked: bool
    deletable: bool
    userId: str
    romaji: str | None = Field(default=None)


class _Tags(BasePixivModel):
    authorId: str
    isLocked: bool
    tags: list[_TagItem] = Field(default_factory=list)
    writable: bool
    success: bool


class _LayoutPosition(BasePixivModel):
    x: int
    y: int


class _LayoutSize(BasePixivModel):
    x: int
    y: int


class _Layout(BasePixivModel):
    position: _LayoutPosition
    size: _LayoutSize


class _Tile(BasePixivModel):
    id: str
    layout: _Layout
    status: str
    type: str
    workType: str | None = Field(default=None)
    workId: str | None = Field(default=None)
    quotePage: str | None = Field(default=None)
    text: str | None = Field(default=None)
    background: str | None = Field(default=None)
    textSize: str | None = Field(default=None)
    align: str | None = Field(default=None)
    fontType: str | None = Field(default=None)


class _Detail(BasePixivModel):
    tags: _Tags
    tiles: list[_Tile]


class _CollectionData(BasePixivModel):
    detail: _Detail
    userCollections: dict[str, _CollectionItem] = Field(default_factory=dict)


class _CollectionBody(BasePixivModel):
    tagTranslation: dict[str, _TagTranslationItem] = Field(default_factory=dict)
    thumbnails: _Thumbnails
    users: list[BaseUserData]
    data: _CollectionData


class PixivCollection(BasePixivModel):
    """Pixiv 珍藏册内容数据"""
    body: _CollectionBody
    error: bool
    message: str

    @property
    def collection_detail(self) -> _CollectionItem:
        collections = self.body.thumbnails.collection
        if len(collections) == 1:
            return collections[0]
        raise ValueError('Invalid collection detail')

    @property
    def collection_illust_ids(self) -> list[str]:
        tile_work_ids = {
            x.workId for x in self.body.data.detail.tiles
            if x.workId and x.workType == 'illust'
        }
        thumbnail_ids = [x.id for x in self.body.thumbnails.illust]
        if tile_work_ids == set(thumbnail_ids):
            return thumbnail_ids
        raise ValueError('Invalid collection illust ids')


class _TagRecommendCollectionId(BasePixivModel):
    tag: str
    ids: list[str] = Field(default_factory=list)


class _TopPage(BasePixivModel):
    myCollectionIds: list[str] = Field(default_factory=list)
    recommendCollectionIds: list[str] = Field(default_factory=list)
    everyoneCollectionIds: list[str] = Field(default_factory=list)
    tagRecommendCollectionIds: list[_TagRecommendCollectionId] = Field(default_factory=list)


class _TopCollectionBody(BasePixivModel):
    thumbnails: _Thumbnails
    page: _TopPage


class PixivTopCollections(BasePixivModel):
    """Pixiv 珍藏册首页推荐内容数据"""
    body: _TopCollectionBody
    error: bool
    message: str


__all__ = [
    'PixivCollection',
    'PixivTopCollections',
]
