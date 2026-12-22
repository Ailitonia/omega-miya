"""
@Author         : Ailitonia
@Date           : 2026/9/23 20:48
@FileName       : test_006_pixiv_api
@Project        : omega-miya
@Description    : pixiv api 单元测试

真实请求的核验分三层: 原始响应(raw json/html)断言 -> 数据模型交叉核验 -> 公开方法结果一致性
页面解析的核验基准由测试内独立的 xpath/正则从同一份原始 HTML 提取, 不复用 PixivParser 实现

真实请求用例默认跳过, 需用户手动设置 PIXIV_API_REAL_TEST=1 环境变量后发起;
发起前须确保 .env.test 中已配置有效的 PIXIV_PHPSESSID

真实请求用例不使用固化样本 id, 样本动态取自 Session 上下文:
用户为 Session 用户及其关注列表前 5 个用户; 作品为最新收藏与关注动态(最新发布)中首个可用作品;
动图与合集型特辑从候选池有界扫描; 珍藏册从首页推荐候选有界扫描, 优先全年龄且非空的详情;
取样失败时相关用例跳过而非失败
@GitHub         : https://github.com/Ailitonia
@Software       : PyCharm
"""

import asyncio
import re
from datetime import datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

import pytest
from lxml import etree

from tests.test_003_web.helpers import require_env_flag

if TYPE_CHECKING:
    from src.utils.pixiv_api import PixivArtwork, PixivUser

requires_live = require_env_flag('PIXIV_API_REAL_TEST')
"""真实请求验证类门禁: 日常运行 (含全量套件) 一律跳过, 由用户手动设置环境变量后发起"""


@pytest.fixture
async def _throttle_requests():
    """pixiv 真实接口请求节流(仅真实请求用例, 每个用例结束后等待 1s)"""
    yield
    await asyncio.sleep(1)


async def throttled_get_json(url: str, params: Any = None) -> Any:
    """请求 pixiv 接口 JSON 并等待 1s(请求节流)"""
    from src.utils.pixiv_api import PixivCommon

    result = await PixivCommon._get_resource_as_json(url=url, params=params)
    await asyncio.sleep(1)
    return result


async def _fetch_user_raw(api: 'PixivUser') -> SimpleNamespace:
    """抓取指定用户的 data/profile 原始响应(请求间 1s 节流)"""
    raw_user = await throttled_get_json(url=api.data_url, params={'lang': 'zh'})
    raw_profile = await throttled_get_json(url=api.profile_url, params={'lang': 'zh'})
    return SimpleNamespace(api=api, raw_user=raw_user, raw_profile=raw_profile)


async def _fetch_artwork_sample(candidates: list[str], *, with_ugoira: bool = False) -> SimpleNamespace | None:
    """按候选序抓取首个可用作品样本(data + pages, with_ugoira 时含 ugoira_meta)

    候选作品可能已被删除/转私密(error=True), 最多尝试前 5 个候选, 全部不可用返回 None
    """
    from src.utils.pixiv_api import PixivArtwork

    for pid in candidates[:5]:
        api = PixivArtwork(pid=pid)
        raw_data = await throttled_get_json(url=api.data_url)
        if raw_data.get('error'):
            continue
        raw_pages = await throttled_get_json(url=api.page_data_url)
        if raw_pages.get('error'):
            continue
        raw_ugoira = None
        if with_ugoira and raw_data['body']['illustType'] == 2:
            raw_ugoira = await throttled_get_json(url=api.ugoira_meta_url)
        return SimpleNamespace(api=api, raw_data=raw_data, raw_pages=raw_pages, raw_ugoira=raw_ugoira)
    return None


async def _fetch_collection_sample(candidates: list[str]) -> SimpleNamespace | None:
    """按候选序抓取首个可用的非空珍藏册, 最多尝试前 5 个候选"""
    from src.utils.pixiv_api import PixivCommon

    for cid in candidates[:5]:
        raw = await throttled_get_json(
            url=f'{PixivCommon._get_root_url()}/ajax/collection/{cid}', params={'lang': 'zh'}
        )
        if raw.get('error'):
            continue
        body = raw.get('body')
        sample = SimpleNamespace(cid=cid, raw=raw)
        if not isinstance(body, dict):
            return sample
        thumbnails = body.get('thumbnails')
        if not isinstance(thumbnails, dict) or not isinstance(thumbnails.get('illust'), list):
            return sample
        data = body.get('data')
        detail = data.get('detail') if isinstance(data, dict) else None
        tiles = detail.get('tiles') if isinstance(detail, dict) else None
        if not isinstance(tiles, list):
            return sample

        has_illust_tiles = any(x.get('workId') and x.get('workType') == 'illust' for x in tiles)
        if not thumbnails['illust'] and not has_illust_tiles:
            continue
        return sample
    return None


@pytest.fixture(scope='module')
async def session_user_sample() -> SimpleNamespace:
    """Session 用户样本(cookie 对应的默认用户)"""
    from src.utils.pixiv_api import PixivUser

    try:
        api = PixivUser.init_default_user()
    except ValueError as e:
        pytest.skip(f'未配置 Pixiv Cookie, 跳过 Session 用户样本测试: {e}')
    return await _fetch_user_raw(api)


@pytest.fixture(scope='module')
async def following_users_samples(session_user_sample: SimpleNamespace) -> SimpleNamespace:
    """Session 用户关注列表前 5 个用户样本(含关注列表原始响应)"""
    from src.utils.pixiv_api import PixivUser

    api: PixivUser = session_user_sample.api
    raw_following = await throttled_get_json(
        url=api.follow_user_url,
        params={'offset': 0, 'limit': 24, 'rest': 'show', 'acceptingRequests': 0, 'lang': 'zh'},
    )

    samples = []
    for item in (raw_following.get('body', {}).get('users') or [])[:5]:
        samples.append(await _fetch_user_raw(PixivUser(uid=item['userId'])))
    return SimpleNamespace(raw_following=raw_following, samples=samples)


@pytest.fixture(scope='module')
async def artwork_pool_sample() -> SimpleNamespace:
    """作品候选池: 最新收藏(默认用户收藏第 1 页) + 最新发布(关注动态第 1 页)

    候选序列按来源顺序排列并优先 xRestrict=0 的作品; 动图候选取自两池前 10 条中的 illustType=2
    """
    from src.utils.pixiv_api import PixivCommon

    try:
        uid = PixivCommon._get_default_user_id()
    except ValueError as e:
        pytest.skip(f'未配置 Pixiv Cookie, 跳过作品取样: {e}')

    raw_bookmarks = await throttled_get_json(
        url=f'{PixivCommon._get_root_url()}/ajax/user/{uid}/illusts/bookmarks',
        params={'tag': '', 'offset': 0, 'limit': 48, 'rest': 'show', 'lang': 'zh'},
    )
    raw_follow_latest = await throttled_get_json(
        url=f'{PixivCommon._get_root_url()}/ajax/follow_latest/illust',
        params={'mode': 'all', 'lang': 'zh', 'p': 1},
    )

    bookmark_works = raw_bookmarks.get('body', {}).get('works') or []
    follow_body = raw_follow_latest.get('body', {})
    latest_thumbs = {str(x['id']): x for x in follow_body.get('thumbnails', {}).get('illust', [])}
    latest_ids = [str(x) for x in follow_body.get('page', {}).get('ids', [])]

    bookmark_safe = [str(x['id']) for x in bookmark_works if not x.get('xRestrict')]
    latest_safe = [x for x in latest_ids if not latest_thumbs.get(x, {}).get('xRestrict')]
    pool_items = [*bookmark_works[:10], *list(latest_thumbs.values())[:10]]
    return SimpleNamespace(
        raw_bookmarks=raw_bookmarks,
        raw_follow_latest=raw_follow_latest,
        bookmark_candidates=bookmark_safe or [str(x['id']) for x in bookmark_works],
        latest_candidates=latest_safe or latest_ids,
        ugoira_candidates=[str(x['id']) for x in pool_items if x.get('illustType') == 2],
    )


@pytest.fixture(scope='module')
async def bookmark_artwork_sample(artwork_pool_sample: SimpleNamespace) -> SimpleNamespace | None:
    """最新收藏作品样本(候选池中首个可用作品)"""
    return await _fetch_artwork_sample(artwork_pool_sample.bookmark_candidates)


@pytest.fixture(scope='module')
async def latest_artwork_sample(artwork_pool_sample: SimpleNamespace) -> SimpleNamespace | None:
    """最新发布作品样本(关注动态第 1 页中首个可用作品)"""
    return await _fetch_artwork_sample(artwork_pool_sample.latest_candidates)


@pytest.fixture(scope='module')
async def ugoira_artwork_sample(artwork_pool_sample: SimpleNamespace) -> SimpleNamespace | None:
    """动图作品样本(候选池前 10 条中首个动图, 无则 None)"""
    return await _fetch_artwork_sample(artwork_pool_sample.ugoira_candidates, with_ugoira=True)


def _collection_candidates(raw_top: dict) -> list[str]:
    """从珍藏册首页响应提取去重候选 CID, 并优先排列全年龄条目"""
    body = raw_top.get('body') or {}
    page = body.get('page') or {}
    candidate_groups = [
        page.get('recommendCollectionIds') or [],
        page.get('everyoneCollectionIds') or [],
        page.get('myCollectionIds') or [],
        *(item.get('ids') or [] for item in page.get('tagRecommendCollectionIds') or []),
    ]
    candidates = list(dict.fromkeys(str(cid) for group in candidate_groups for cid in group))
    x_restrict_map = {
        str(item.get('id')): item.get('xRestrict') or 0
        for item in (body.get('thumbnails') or {}).get('collection') or []
    }
    return sorted(candidates, key=lambda cid: bool(x_restrict_map.get(cid, 0)))


@pytest.fixture(scope='module')
async def top_collections_sample() -> SimpleNamespace:
    """珍藏册首页样本及动态候选 CID(供首页与详情真实请求用例共用)"""
    from src.utils.pixiv_api import PixivCommon

    raw = await throttled_get_json(
        url=f'{PixivCommon._get_root_url()}/ajax/top/collection', params={'lang': 'zh'}
    )
    return SimpleNamespace(raw=raw, candidates=_collection_candidates(raw))


@pytest.fixture(scope='module')
async def collection_sample(top_collections_sample: SimpleNamespace) -> SimpleNamespace | None:
    """首个可用的非空珍藏册详情样本"""
    assert_no_error(top_collections_sample.raw, 'top collections', hint='cookies may be invalid')
    return await _fetch_collection_sample(top_collections_sample.candidates)


@pytest.fixture(scope='module')
async def show_page() -> SimpleNamespace:
    """pixivision 导览页样本(页面内容 + 解析结果)"""
    from src.utils.pixiv_api import Pixivision
    from src.utils.pixiv_api.helper import PixivParser

    content = await Pixivision.get_resource_as_text(
        url=Pixivision._get_illustration_url(), params={'p': 1, 'lang': 'zh'}
    )
    parsed = await PixivParser.parse_pixivision_show_page(
        content=content, root_url=Pixivision._get_root_url()
    )
    return SimpleNamespace(content=content, parsed=parsed, root_url=Pixivision._get_root_url())


@pytest.fixture(scope='module')
async def article_pages_sample(show_page: SimpleNamespace) -> list[SimpleNamespace]:
    """pixivision 文章页样本: 导览页前 10 篇特辑的页面内容与解析结果(请求间 1s 节流)"""
    from src.utils.pixiv_api import Pixivision
    from src.utils.pixiv_api.helper import PixivParser

    pages = []
    for item in show_page.parsed.illustrations[:10]:
        content = await Pixivision.get_resource_as_text(url=f'{Pixivision._get_articles_url()}/{item.aid}')
        parsed = await PixivParser.parse_pixivision_article_page(
            content=content, root_url=Pixivision._get_root_url()
        )
        pages.append(SimpleNamespace(aid=item.aid, content=content, parsed=parsed))
        await asyncio.sleep(1)
    return pages


def assert_no_error(raw: Any, label: str, *, hint: str = '') -> None:
    """接口原始响应 error 标记核验(应为 False), hint 为附加排查提示"""
    suffix = f' ({hint})' if hint else ''
    assert raw.get('error') is False, f'{label} error: {raw.get("message")}{suffix}'


def assert_numeric(value: Any, label: str = 'value') -> None:
    """纯数字字段核验(字符串化后应整体匹配 \\d+)"""
    assert re.fullmatch(r'\d+', str(value)), f'illegal {label}: {value!r}'


def _content_keys(content: Any) -> list[str]:
    """profile 接口作品索引的键集合(无内容时接口返回空列表, 按空字典处理)"""
    return list(content.keys()) if isinstance(content, dict) else []


def _gt_user_search_page(content: str) -> dict[str, Any]:
    """独立基准提取: pixiv 用户搜索结果页(不复用 PixivParser 实现)"""
    html = etree.HTML(content)

    users: dict[str, str] = {}
    thumbs: dict[str, list[str]] = {}
    for li in html.xpath('//li[contains(@class, "list-none")]'):
        uid = None
        for a in li.xpath('.//a[@data-ga4-label="user_name_link"]'):
            matched = re.search(r'/users/(\d+)', a.attrib.get('href') or '')
            if matched is not None:
                uid = matched.group(1)
                users[uid] = ''.join(a.itertext()).strip()
        if uid is not None:
            thumbs[uid] = [
                img.attrib['src']
                for img in li.xpath('.//div[@type="illust"]//img')
                if img.attrib.get('src')
            ]

    h1 = html.xpath('//h1')
    title = h1[0].text if h1 else None
    count_spans = html.xpath('//h1/following-sibling::div/span[1]')
    count = count_spans[0].text if count_spans else None
    return {'title': title, 'count': count, 'users': users, 'thumbs': thumbs}


def _extract_cards(context: Any, xpath: str) -> list[dict[str, Any]]:
    """独立基准提取: 特辑卡片条目(导览页卡片与文章页合集卡片共用提取逻辑)"""
    items = []
    for card in context.xpath(xpath):
        link = card.xpath('.//h2/a')
        thumb_div = card.xpath('.//div[@class="_thumbnail"]')
        if not link or not thumb_div:
            continue
        href = link[0].attrib.get('href') or ''
        aid_matched = re.search(r'/a/(\d+)', href)
        thumb_matched = re.search(r'url\((.*?)\)', thumb_div[0].attrib.get('style') or '')
        if aid_matched is None or thumb_matched is None:
            continue
        tags = []
        for tag_a in card.xpath('.//ul/li/a[contains(@href, "/t/")]'):
            tag_href = tag_a.attrib.get('href') or ''
            tid_matched = re.search(r'/t/(\d+)', tag_href)
            if tid_matched is not None:
                # 保留原始 href(相对或绝对), 由用例用 urllib.parse.urljoin 独立合成期望 url
                tags.append({
                    'id': tid_matched.group(1),
                    'name': ''.join(tag_a.itertext()).strip(),
                    'href': tag_href,
                })
        items.append({
            'aid': aid_matched.group(1),
            'title': ''.join(link[0].itertext()).strip(),
            'href': href,
            'thumbnail': thumb_matched.group(1).strip('\'" '),
            'tags': tags,
        })
    return items


def _gt_pixivision_show_page(content: str) -> list[dict[str, Any]]:
    """独立基准提取: pixivision 导览页特辑卡片(不复用 PixivParser 实现)"""
    html = etree.HTML(content)
    return _extract_cards(html, '//li[@class="article-card-container"]')


def _gt_pixivision_article_page(content: str) -> dict[str, Any]:
    """独立基准提取: pixivision 文章页(不复用 PixivParser 实现)"""
    html = etree.HTML(content)
    main = html.xpath('//div[@class="_article-main"]')[0]

    title = ''.join(main.xpath('.//h1[@class="am__title"]')[0].itertext()).strip()
    eyecatch_nodes = main.xpath('.//div[@class="_article-illust-eyecatch"]//img')
    eyecatch = eyecatch_nodes[0].attrib.get('src') if eyecatch_nodes else None
    desc_nodes = main.xpath('.//div[@class="am__body"]/div//div[contains(@class, "_medium-editor-text")]')
    description = ' '.join(''.join(desc_nodes[0].itertext()).split()) if desc_nodes else ''

    artworks = []
    for work in main.xpath('.//div[@class="am__work"]'):
        link = work.xpath('.//div[@class="am__work__main"]/a[@class="inner-link"]')
        if not link:
            continue
        href = link[0].attrib.get('href') or ''
        pid_matched = re.search(r'pixiv\.net/(?:artworks|i)/(\d+)', href) or re.search(r'illust_id=(\d+)', href)
        title_nodes = work.xpath('.//h3[@class="am__work__title"]/a')
        user_nodes = work.xpath('.//p[@class="am__work__user-name"]/a')
        img_nodes = link[0].xpath('.//img')
        artworks.append({
            'pid': pid_matched.group(1) if pid_matched is not None else None,
            'url': href,
            'title': ''.join(title_nodes[0].itertext()).strip() if title_nodes else None,
            'user': ''.join(user_nodes[0].itertext()).strip() if user_nodes else None,
            'image': img_nodes[0].attrib.get('src') if img_nodes else None,
        })

    collections = _extract_cards(main, './/article[contains(@class, "spotlight")]')

    article_tags = []
    # 文章底部标签的实际结构为 ul._tag-list > li.tls__list-item-container > a, 链接实际为相对路径
    for tag_a in main.xpath('./div//ul[@class="_tag-list"]/li[@class="tls__list-item-container"]/a'):
        tag_href = tag_a.attrib.get('href') or ''
        tid_matched = re.search(r'/t/(\d+)', tag_href)
        if tid_matched is not None:
            article_tags.append({
                'id': tid_matched.group(1),
                'name': ''.join(tag_a.itertext()).strip(),
                'href': tag_href,
            })

    return {
        'title': title,
        'eyecatch': eyecatch,
        'description': description,
        'artworks': artworks,
        'collections': collections,
        'tags': article_tags,
    }


def _assert_artwork_raw(sample: SimpleNamespace) -> None:
    """作品样本核验: data/pages 原始响应断言 + 模型交叉核验"""
    from src.utils.pixiv_api.model import PixivIllustData, PixivIllustPages

    raw = sample.raw_data
    assert raw.get('error') is False, f'illust data error: {raw.get("message")}'
    body = raw['body']

    # raw 核验: 关键字段存在性/类型/取值
    assert str(body['illustId']) == sample.api.pid
    assert isinstance(body['illustTitle'], str)
    assert body['illustTitle'], 'illustTitle is empty'
    assert isinstance(body['tags'], dict)
    assert isinstance(body['tags']['tags'], list)
    for tag in body['tags']['tags']:
        assert isinstance(tag['tag'], str)
        assert isinstance(tag['locked'], bool)
    assert re.fullmatch(r'\d+', str(body['userId']))
    for key in ('mini', 'thumb', 'small', 'regular', 'original'):
        assert body['urls'][key].startswith('https://i.pximg.net/'), f'illegal {key} url'
    for key in ('bookmarkCount', 'likeCount', 'commentCount', 'responseCount', 'viewCount', 'pageCount'):
        assert isinstance(body[key], int), f'illegal {key}'
        assert body[key] >= 0, f'illegal {key}'
    assert isinstance(body['xRestrict'], int)
    assert isinstance(body['aiType'], int)
    # 发布相关时间应为可解析的 ISO 8601 字符串
    for key in ('createDate', 'uploadDate'):
        assert isinstance(body[key], str), f'illegal {key}'
        datetime.fromisoformat(body[key])
    if body.get('reuploadDate') is not None:
        datetime.fromisoformat(body['reuploadDate'])

    # 模型交叉核验
    data = PixivIllustData.model_validate(raw)
    assert data.body.illustId == str(body['illustId'])
    assert data.body.illustTitle == body['illustTitle']
    assert data.body.userId == str(body['userId'])
    assert data.body.bookmarkCount == body['bookmarkCount']
    assert data.body.pageCount == body['pageCount']
    # 发布相关时间与 raw 一致, reuploadDate 缺省为 None
    assert data.body.createDate == body['createDate']
    assert data.body.uploadDate == body['uploadDate']
    assert data.body.reuploadDate == body.get('reuploadDate')
    # tag_info 迁移核验: 原始 tags 对象迁入 tag_info, 父类列表字段保持默认空
    assert data.body.tags == []
    assert data.body.tag_info.all_tags == list(dict.fromkeys(
        [x['tag'] for x in body['tags']['tags']]
        + [t for x in body['tags']['tags'] for t in x.get('translation', {}).values()]
    ))
    # parsed_description 不应残留 HTML 标签
    assert '<br' not in data.body.parsed_description
    assert '<a ' not in data.body.parsed_description

    # raw pages 核验: 多页列表长度与作品 pageCount 一致, 每页四档 url 与尺寸
    raw_pages = sample.raw_pages
    assert raw_pages.get('error') is False, f'illust pages error: {raw_pages.get("message")}'
    pages_body = raw_pages['body']
    assert isinstance(pages_body, list)
    assert len(pages_body) == body['pageCount']
    for item in pages_body:
        for key in ('thumb_mini', 'small', 'regular', 'original'):
            assert item['urls'][key].startswith('https://i.pximg.net/')
        assert item['width'] > 0
        assert item['height'] > 0

    # 模型交叉核验
    pages = PixivIllustPages.model_validate(raw_pages)
    assert sorted(pages.index_pages.keys()) == list(range(len(pages_body)))
    assert pages.index_pages[0].original == pages_body[0]['urls']['original']
    assert len(pages.type_pages.original) == len(pages_body)
    assert len(pages.type_pages.regular) == len(pages_body)
    assert len(pages.type_pages.small) == len(pages_body)
    assert len(pages.type_pages.thumb_mini) == len(pages_body)


async def _assert_artwork_full(sample: SimpleNamespace) -> None:
    """作品样本方法层核验: query_artwork 汇总数据与 raw 逐字段一致(同实例, 缓存生效不重复请求)"""
    api: PixivArtwork = sample.api
    full = await api.query_artwork()
    body = sample.raw_data['body']

    assert full.pid == str(body['illustId'])
    assert full.title == body['illustTitle']
    assert full.uid == str(body['userId'])
    assert full.uname == body['userName']
    assert full.width == body['width']
    assert full.height == body['height']
    # 统计字段为易变数据, raw 抓取与 query_artwork 请求间可能变化, 核验单调不降
    assert full.bookmark_count >= body['bookmarkCount']
    assert full.like_count >= body['likeCount']
    assert full.view_count >= body['viewCount']
    assert full.page_count == body['pageCount']
    assert full.illust_type == body['illustType']
    assert full.sanity_level == body['xRestrict']
    assert full.ai_level == body['aiType']
    assert full.orig_url == body['urls']['original']
    assert full.regular_url == body['urls']['regular']
    assert len(full.index_pages) == len(sample.raw_pages['body'])

    # 发布时间核验: 与 raw 独立推导的期望值一致(reuploadDate 优先, 回退 uploadDate), 且为 tz-aware
    expected_published_at = datetime.fromisoformat(body.get('reuploadDate') or body['uploadDate']).astimezone()
    assert full.published_at == expected_published_at
    assert full.published_at.utcoffset() is not None

    # 依据 raw 独立推导 is_r18/is_ai 期望值并比对
    raw_tags = [x['tag'] for x in body['tags']['tags']]
    raw_tags.extend(t for x in body['tags']['tags'] for t in x.get('translation', {}).values())
    expected_r18 = body['xRestrict'] >= 1 or any(re.fullmatch(r'[Rr]-18[Gg]?', x) for x in raw_tags)
    expected_ai = body['aiType'] >= 2 or any(
        re.fullmatch(r'([Nn]ovel[Aa][Ii]([Dd]iffusion)?|[Ss]table[Dd]iffusion)', x)
        or re.fullmatch(r'(AI|ai)(生成|-[Gg]enerated|イラスト|绘图)', x)
        for x in raw_tags
    )
    assert full.is_r18 == expected_r18
    assert full.is_ai == expected_ai
    if full.is_ai:
        assert full.tags[0] == 'AI生成'
        assert not any(re.fullmatch(r'(AI|ai)(生成|-[Gg]enerated|イラスト|绘图)', x) for x in full.tags[1:])

    # 缓存核验: 重复查询返回同一对象且不重复请求
    assert await api.query_artwork() is full

    # 动图样本核验: ugoira_meta 与 raw 一致, 非动图作品不应携带动图元数据
    if body['illustType'] == 2:
        assert full.ugoira_meta is not None
        if sample.raw_ugoira is not None:
            assert full.ugoira_meta.src == sample.raw_ugoira['body']['src']
            assert len(full.ugoira_meta.frames) == len(sample.raw_ugoira['body']['frames'])
    else:
        assert full.ugoira_meta is None


def _assert_user_raw(sample: SimpleNamespace) -> None:
    """用户样本核验: data/profile 原始响应断言 + 模型交叉核验"""
    from src.utils.pixiv_api.model import PixivUserData, PixivUserProfile

    raw = sample.raw_user
    assert raw.get('error') is False, f'user {sample.api.uid} data error: {raw.get("message")}'
    body = raw['body']
    assert str(body['userId']) == sample.api.uid
    assert isinstance(body['name'], str)
    assert body['name'], 'user name is empty'
    assert body['image'].startswith('https://i.pximg.net/')
    assert body['imageBig'].startswith('https://i.pximg.net/')

    data = PixivUserData.model_validate(raw)
    assert data.body.userId == str(body['userId'])
    assert data.body.name == body['name']

    raw_profile = sample.raw_profile
    assert raw_profile.get('error') is False, f'user {sample.api.uid} profile error: {raw_profile.get("message")}'
    profile_body = raw_profile['body']

    # raw 核验: 作品索引为 {pid: 内容|null} 映射, 无内容时该类型为空列表(接口实际行为)
    for key in ('illusts', 'manga', 'novels'):
        content_map = profile_body[key]
        if isinstance(content_map, list):
            assert content_map == [], f'{key} is non-empty list: {content_map}'
            continue
        assert isinstance(content_map, dict), f'{key} is not dict: {type(content_map)}'
        assert all(re.fullmatch(r'\d+', str(pid)) for pid in content_map), f'illegal pid in {key}'
        assert all(v is None or isinstance(v, dict) for v in content_map.values())

    # 模型交叉核验
    profile = PixivUserProfile.model_validate(raw_profile)
    assert profile.body.illust_list == _content_keys(profile_body['illusts'])
    assert profile.body.manga_list == _content_keys(profile_body['manga'])
    assert profile.body.novel_list == _content_keys(profile_body['novels'])


async def _assert_user_full(sample: SimpleNamespace) -> None:
    """用户样本方法层核验: query_user 汇总数据与 raw 逐字段一致(同实例, 缓存生效不重复请求)"""
    api: PixivUser = sample.api
    full = await api.query_user()

    assert full.user_id == str(sample.raw_user['body']['userId'])
    assert full.name == sample.raw_user['body']['name']
    assert full.image.startswith('https://i.pximg.net/')
    assert full.illusts == _content_keys(sample.raw_profile['body']['illusts'])
    assert full.manga == _content_keys(sample.raw_profile['body']['manga'])
    assert full.novels == _content_keys(sample.raw_profile['body']['novels'])

    # manga_illusts 必须为数值降序
    combined = full.manga_illusts
    assert combined == sorted(combined, key=int, reverse=True)

    # 缓存核验
    assert await api.query_user() is full


def _require_following_samples(following_users_samples: SimpleNamespace) -> list[SimpleNamespace]:
    """关注列表样本准入核验: 关注列表为空时跳过, 返回用户样本列表"""
    raw_following = following_users_samples.raw_following
    assert raw_following.get('error') is False, f'following users error: {raw_following.get("message")}'

    samples = following_users_samples.samples
    if not samples:
        pytest.skip('Session 用户关注列表为空')
    # 取样数量应为关注数与前 5 的较小值
    assert len(samples) == min(5, len(raw_following['body']['users']))
    return samples


@requires_live
@pytest.mark.usefixtures('_throttle_requests')
class TestPixivCommon:
    """Pixiv 主站通用接口(真实请求 + 原始 JSON 核验)"""

    async def test_query_ranking(self):
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivRanking

        url = f'{PixivCommon._get_root_url()}/ranking.php'
        raw_p1 = await throttled_get_json(
            url=url, params={'format': 'json', 'mode': 'daily', 'p': 1, 'content': 'illust'}
        )
        raw_p2 = await PixivCommon._get_resource_as_json(
            url=url, params={'format': 'json', 'mode': 'daily', 'p': 2, 'content': 'illust'}
        )

        # raw 核验: 每页 50 条, rank 连续递增
        assert len(raw_p1['contents']) == 50, f'page1 contents length unexpected: {len(raw_p1["contents"])}'
        assert len(raw_p2['contents']) == 50, f'page2 contents length unexpected: {len(raw_p2["contents"])}'
        assert [x['rank'] for x in raw_p1['contents']] == list(range(1, 51))
        assert [x['rank'] for x in raw_p2['contents']] == list(range(51, 101))
        for item in raw_p1['contents'][:5]:
            assert_numeric(item['illust_id'], 'illust_id')
            # ranking 接口的 url 字段为作品缩略图链接而非作品页链接
            assert item['url'].startswith('https://i.pximg.net/'), f'illegal url: {item["url"]!r}'

        # 模型交叉核验
        ranking_p1 = PixivRanking.model_validate(raw_p1)
        assert ranking_p1.page == raw_p1['page'] == 1
        assert [x.illust_id for x in ranking_p1.contents] == [str(x['illust_id']) for x in raw_p1['contents']]
        assert [x.user_id for x in ranking_p1.contents] == [str(x['user_id']) for x in raw_p1['contents']]
        assert [x.rank for x in ranking_p1.contents] == [x['rank'] for x in raw_p1['contents']]

        # 方法层核验: 翻页后 get_ranking 按全局名次取页内条目
        ranking_p2 = await PixivCommon.query_ranking(mode='daily', content='illust', page=2)
        assert ranking_p2.page == 2
        assert ranking_p2.get_ranking(60).rank == 60
        assert ranking_p2.get_ranking(51).rank == 51
        assert ranking_p2.get_ranking(100).rank == 100
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking_p2.get_ranking(10)

    async def test_search(self):
        from urllib.parse import quote

        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivSearchingResult

        word = '原创'
        url = f'{PixivCommon._get_root_url()}/ajax/search/illustrations/{quote(word, safe="")}'
        params = {'order': 'date_d', 'mode': 'safe', 'p': '1', 's_mode': 's_tag', 'lang': 'zh'}
        raw = await PixivCommon._get_resource_as_json(url=url, params=params)

        # raw 核验
        assert_no_error(raw, 'search')
        body = raw['body']
        assert body['illust']['data'], 'search result illust data is empty'
        assert isinstance(body['illust']['total'], int)
        assert body['illust']['total'] > 0
        for item in body['illust']['data'][:5]:
            assert_numeric(item['id'], 'id')
            assert_numeric(item['userId'], 'userId')
            assert isinstance(item['title'], str)
            assert item['title'], 'title is empty'
            assert isinstance(item['tags'], list)
            assert all(isinstance(x, str) for x in item['tags']), 'tags element is not str'

        # 模型交叉核验
        result = PixivSearchingResult.model_validate(raw)
        assert result.error is False
        assert isinstance(result.message, str)
        assert [x.id for x in result.body.illust.data] == [str(x['id']) for x in body['illust']['data']]
        assert [x.tags for x in result.body.illust.data] == [x['tags'] for x in body['illust']['data']]
        assert [x.id for x in result.artworks] == [
            str(x['id']) for content in (body.get('illustManga'), body.get('illust'), body.get('manga'))
            if content for x in content['data']
        ]

        # 方法层核验(动态接口, 仅结构断言)
        method_result = await PixivCommon.search(word=word, domain='illustrations')
        assert method_result.error is False
        assert method_result.body.illust.data, 'search method returned empty data'

    async def test_search_popular_condition(self):
        from src.exception import WebSourceException
        from src.utils.pixiv_api import PixivCommon

        # popular_d 排序为 pixiv 高级会员限定, 非会员账号接口将返回 error, 两种行为均核验
        exception = None
        try:
            result = await PixivCommon.search_by_default_popular_condition(word='阿米娅')
        except WebSourceException as e:
            exception = e

        if exception is not None:
            assert exception.status_code == 400
            assert exception.message, 'error message is empty'
            return
        assert result.error is False
        assert result.body.illust.data, 'popular search returned empty data'

    async def test_query_discovery_artworks(self):
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivDiscovery

        url = f'{PixivCommon._get_root_url()}/ajax/discovery/artworks'
        raw = await PixivCommon._get_resource_as_json(url=url, params={'mode': 'safe', 'limit': 60, 'lang': 'zh'})

        assert_no_error(raw, 'discovery')
        body = raw['body']
        assert body['recommendedIllusts'], 'discovery recommendedIllusts is empty'
        for item in body['recommendedIllusts'][:5]:
            assert_numeric(item['illustId'], 'illustId')
        assert body['thumbnails']['illust'], 'discovery thumbnails illust is empty'
        for item in body['thumbnails']['illust'][:5]:
            assert isinstance(item['urls'], dict)
            assert '250x250' in item['urls']

        result = PixivDiscovery.model_validate(raw)
        assert result.recommend_pids == [str(x['illustId']) for x in body['recommendedIllusts']]
        assert [x.id for x in result.recommend_illusts] == [str(x['id']) for x in body['thumbnails']['illust']]

        method_result = await PixivCommon.query_discovery_artworks()
        assert method_result.error is False
        assert method_result.recommend_pids, 'discovery method returned empty pids'

    async def test_query_top_illust(self):
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivTop

        url = f'{PixivCommon._get_root_url()}/ajax/top/illust'
        raw = await PixivCommon._get_resource_as_json(url=url, params={'mode': 'all', 'lang': 'zh'})

        assert_no_error(raw, 'top illust')
        body = raw['body']
        assert body['page']['recommend']['ids'], 'top illust recommend ids is empty'
        for pid in body['page']['recommend']['ids'][:10]:
            assert_numeric(pid, 'recommend id')

        result = PixivTop.model_validate(raw)
        assert result.recommend_pids == [str(x) for x in body['page']['recommend']['ids']]

        method_result = await PixivCommon.query_top_illust()
        assert method_result.error is False
        assert method_result.recommend_pids, 'top illust method returned empty pids'

    async def test_query_top_collections(self, top_collections_sample: SimpleNamespace):
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivTopCollections

        raw = top_collections_sample.raw
        assert_no_error(raw, 'top collections', hint='cookies may be invalid')
        body = raw['body']
        page = body['page']

        # raw 核验: 四类推荐索引与缩略图结构, ID 均应为数字
        for key in ('myCollectionIds', 'recommendCollectionIds', 'everyoneCollectionIds'):
            assert isinstance(page[key], list)
            for cid in page[key][:10]:
                assert_numeric(cid, key)
        assert isinstance(page['tagRecommendCollectionIds'], list)
        for item in page['tagRecommendCollectionIds'][:10]:
            assert isinstance(item['tag'], str)
            assert isinstance(item['ids'], list)
            for cid in item['ids'][:10]:
                assert_numeric(cid, 'tag recommend collection id')
        assert isinstance(body['thumbnails']['collection'], list)
        for item in body['thumbnails']['collection'][:5]:
            assert_numeric(item['id'], 'collection id')
            assert isinstance(item['xRestrict'], int)

        # 模型交叉核验: 普通推荐、标签推荐与缩略图均忠实保留原始顺序
        result = PixivTopCollections.model_validate(raw)
        for key in ('myCollectionIds', 'recommendCollectionIds', 'everyoneCollectionIds'):
            assert getattr(result.body.page, key) == [str(x) for x in page[key]]
        assert [x.tag for x in result.body.page.tagRecommendCollectionIds] == [
            x['tag'] for x in page['tagRecommendCollectionIds']
        ]
        assert [x.ids for x in result.body.page.tagRecommendCollectionIds] == [
            [str(cid) for cid in x['ids']] for x in page['tagRecommendCollectionIds']
        ]
        assert [x.id for x in result.body.thumbnails.collection] == [
            str(x['id']) for x in body['thumbnails']['collection']
        ]

        # 方法层核验(动态推荐, 仅核验结构与至少一类非空推荐)
        method_result = await PixivCommon.query_top_collections()
        assert method_result.error is False
        assert (
                method_result.body.page.myCollectionIds
                or method_result.body.page.recommendCollectionIds
                or method_result.body.page.everyoneCollectionIds
                or method_result.body.page.tagRecommendCollectionIds
        ), 'top collections method returned empty recommendations'

    async def test_query_collection(self, collection_sample: SimpleNamespace | None):
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivCollection

        if collection_sample is None:
            pytest.skip('前 5 个候选无可用非空珍藏册')

        cid = collection_sample.cid
        raw = collection_sample.raw
        assert_no_error(raw, f'collection {cid}', hint='cookies may be invalid')
        body = raw['body']

        # raw 核验: 详情应对应唯一珍藏册, 作品 tile 与缩略图覆盖同一 ID 集合
        raw_collections = body['thumbnails']['collection']
        assert len(raw_collections) == 1
        assert str(raw_collections[0]['id']) == cid
        raw_illust_ids = [str(x['id']) for x in body['thumbnails']['illust']]
        raw_tile_ids = {
            str(x['workId']) for x in body['data']['detail']['tiles']
            if x.get('workId') and x.get('workType') == 'illust'
        }
        assert set(raw_illust_ids) == raw_tile_ids
        assert raw_illust_ids, 'collection sample has no illust thumbnails'

        # 模型交叉核验: 详情与有序 ID 均由同一份原始响应独立推导
        result = PixivCollection.model_validate(raw)
        assert result.collection_detail.id == cid
        assert result.collection_illust_ids == raw_illust_ids

        # 方法层核验: 两次请求间允许作品排序变化, 因此仅比较 CID 与 ID 集合
        method_result = await PixivCommon.query_collection(cid=cid)
        assert method_result.collection_detail.id == cid
        assert method_result.collection_illust_ids, 'collection method returned empty illust ids'
        assert set(method_result.collection_illust_ids) == set(raw_illust_ids)

    async def test_query_collection_not_found(self):
        from src.exception import WebSourceException
        from src.utils.pixiv_api import PixivCommon

        # 不存在/已删除的珍藏册: HTTP 404 或业务 error 均应统一包装为 WebSourceException
        with pytest.raises(WebSourceException) as exc_info:
            await PixivCommon.query_collection(cid='99999999999')
        assert exc_info.value.status_code in (400, 404)
        assert exc_info.value.message

    async def test_query_following_user_latest_illust(self, artwork_pool_sample: SimpleNamespace):
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivFollowLatestIllust

        # 复用作品池样本已抓取的关注动态第 1 页原始响应, 不重复请求
        raw = artwork_pool_sample.raw_follow_latest
        assert_no_error(raw, 'follow latest', hint='cookies may be invalid')
        body = raw['body']
        assert isinstance(body['page']['ids'], list)
        for pid in body['page']['ids']:
            assert_numeric(pid, 'id')
        assert isinstance(body['page']['isLastPage'], bool)
        assert isinstance(body['thumbnails']['illust'], list)

        result = PixivFollowLatestIllust.model_validate(raw)
        assert result.illust_ids == [str(x) for x in body['page']['ids']]

        method_result = await PixivCommon.query_following_user_latest_illust(page=1)
        assert method_result.error is False

    async def test_query_bookmarks(self, artwork_pool_sample: SimpleNamespace):
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivBookmark

        # 复用作品池样本已抓取的收藏第 1 页原始响应, 不重复请求
        raw = artwork_pool_sample.raw_bookmarks
        assert_no_error(raw, 'bookmarks', hint='cookies may be invalid')
        body = raw['body']
        assert isinstance(body['total'], int)
        assert body['total'] >= 0
        assert isinstance(body['works'], list)
        assert body['total'] >= len(body['works'])
        for item in body['works'][:5]:
            assert_numeric(item['id'], 'id')

        result = PixivBookmark.model_validate(raw)
        assert result.total == body['total']
        assert result.illust_ids == [str(x['id']) for x in body['works']]

        method_result = await PixivCommon.query_bookmarks()
        assert method_result.error is False
        assert method_result.total == body['total']


@requires_live
@pytest.mark.usefixtures('_throttle_requests')
class TestPixivArtwork:
    """Pixiv 作品接口(真实请求 + 原始 JSON 核验, 样本动态取自最新收藏与关注动态)"""

    async def test_bookmark_artwork_raw(self, bookmark_artwork_sample: SimpleNamespace | None):
        if bookmark_artwork_sample is None:
            pytest.skip('收藏为空或候选作品均不可用')
        _assert_artwork_raw(bookmark_artwork_sample)

    async def test_latest_artwork_raw(self, latest_artwork_sample: SimpleNamespace | None):
        if latest_artwork_sample is None:
            pytest.skip('关注动态为空或候选作品均不可用')
        _assert_artwork_raw(latest_artwork_sample)

    async def test_ugoira_meta_raw(self, ugoira_artwork_sample: SimpleNamespace | None):
        from src.utils.pixiv_api.model import PixivIllustUgoiraMeta

        if ugoira_artwork_sample is None:
            pytest.skip('候选池前 10 条中无动图作品')

        # 样本应为动图
        assert ugoira_artwork_sample.raw_data['body']['illustType'] == 2, 'sample is not ugoira'

        raw = ugoira_artwork_sample.raw_ugoira
        assert raw.get('error') is False, f'ugoira meta error: {raw.get("message")}'
        body = raw['body']
        assert body['src'].startswith('https://')
        assert body['originalSrc'].startswith('https://')
        assert isinstance(body['mime_type'], str)
        assert body['mime_type'], 'mime_type is empty'
        assert body['frames'], 'ugoira frames is empty'
        for frame in body['frames']:
            assert isinstance(frame['file'], str)
            assert frame['file'], 'frame file is empty'
            assert isinstance(frame['delay'], int)
            assert frame['delay'] > 0

        meta = PixivIllustUgoiraMeta.model_validate(raw)
        assert meta.body.src == body['src']
        assert len(meta.body.frames) == len(body['frames'])
        assert [x.file for x in meta.body.frames] == [x['file'] for x in body['frames']]

    async def test_query_artwork_full(
            self,
            bookmark_artwork_sample: SimpleNamespace | None,
            latest_artwork_sample: SimpleNamespace | None,
            ugoira_artwork_sample: SimpleNamespace | None,
    ):
        samples = [
            sample
            for sample in (bookmark_artwork_sample, latest_artwork_sample, ugoira_artwork_sample)
            if sample is not None
        ]
        if not samples:
            pytest.skip('无可用作品样本')
        for sample in samples:
            await _assert_artwork_full(sample)
            await asyncio.sleep(1)

    async def test_query_recommend(self, bookmark_artwork_sample: SimpleNamespace | None):
        from src.utils.pixiv_api.model import PixivIllustRecommend

        if bookmark_artwork_sample is None:
            pytest.skip('收藏为空或候选作品均不可用')

        api: PixivArtwork = bookmark_artwork_sample.api
        raw = await api._get_resource_as_json(url=api.recommend_url, params={'limit': 18, 'lang': 'zh'})

        assert raw.get('error') is False, f'recommend error: {raw.get("message")}'
        body = raw['body']
        assert body['illusts'], 'recommend illusts is empty'
        assert isinstance(body.get('nextIds'), list)
        for item in body['illusts'][:5]:
            assert re.fullmatch(r'\d+', str(item['id'])), f'illegal id: {item["id"]!r}'

        result = PixivIllustRecommend.model_validate(raw)
        assert [x.id for x in result.body.illusts] == [str(x['id']) for x in body['illusts']]
        assert result.illust_ids == [str(x['id']) for x in body['illusts']]

        method_result = await api.query_recommend()
        assert method_result.error is False
        assert method_result.body.illusts, 'recommend method returned empty illusts'
        assert method_result.illust_ids, 'recommend method returned empty illust_ids'

    async def test_get_resource_as_bytes(self, latest_artwork_sample: SimpleNamespace | None):
        from src.utils.pixiv_api import PixivArtwork

        if latest_artwork_sample is None:
            pytest.skip('关注动态为空或候选作品均不可用')

        # 下载作品 regular 图, 核验 referer 链路有效且内容为真实图片
        image_url = latest_artwork_sample.raw_data['body']['urls']['regular']
        content = await PixivArtwork.get_resource_as_bytes(url=image_url, timeout=60)
        assert len(content) > 1024, f'image content too small: {len(content)}'
        assert (
                content.startswith(b'\xff\xd8')  # JPEG
                or content.startswith(b'\x89PNG')  # PNG
                or (content.startswith(b'RIFF') and content[8:12] == b'WEBP')  # WEBP
        ), f'unexpected image magic bytes: {content[:12]!r}'

    async def test_query_artwork_not_found(self):
        from src.exception import WebSourceException
        from src.utils.pixiv_api import PixivArtwork

        # 不存在/已删除的作品: 接口返回 404 状态码或 error 响应体, 两种路径均应包装为 WebSourceException
        api = PixivArtwork(pid=99999999999)
        with pytest.raises(WebSourceException) as exc_info:
            await api.query_artwork()
        assert exc_info.value.status_code in (400, 404)
        assert f'Query {api!r} data failed' in exc_info.value.message


class TestPixivArtworkOffline:
    """PixivArtwork 离线核验(monkeypatch 请求层返回固化响应, 无网络请求)"""

    @staticmethod
    def _patch_requests(monkeypatch: pytest.MonkeyPatch, data_raw: dict) -> None:
        """以固化响应替换请求层: data 接口返回 data_raw, pages 接口返回单页固化响应"""
        from src.utils.pixiv_api import PixivArtwork

        pages_raw = _make_illust_pages_raw()

        async def _fake_get_json(cls, url: str, params: Any = None) -> Any:
            if url.endswith('/pages'):
                return pages_raw
            return data_raw

        monkeypatch.setattr(PixivArtwork, '_get_resource_as_json', classmethod(_fake_get_json))

    @pytest.mark.parametrize(
        ('reupload_date', 'use_reupload'),
        [
            pytest.param(None, False, id='no_reupload'),
            pytest.param('2021-03-01T12:00:00+09:00', True, id='prefer_reupload'),
            pytest.param('', False, id='empty_reupload_fallback'),
        ],
    )
    async def test_published_at(
            self, monkeypatch: pytest.MonkeyPatch, reupload_date: str | None, use_reupload: bool,
    ):
        # reuploadDate 存在且非空时取 reupload 时间(最新版本时间), 缺失或空串时回退 uploadDate; 结果为 tz-aware 本地时间
        from src.utils.pixiv_api import PixivArtwork

        upload_date = '2020-02-12T01:00:00+00:00'
        self._patch_requests(
            monkeypatch,
            _make_illust_data_raw('12345', upload_date=upload_date, reupload_date=reupload_date),
        )

        full = await PixivArtwork(pid='12345').query_artwork()
        assert full.published_at == datetime.fromisoformat(reupload_date if use_reupload else upload_date).astimezone()
        assert full.published_at.utcoffset() is not None


@requires_live
@pytest.mark.usefixtures('_throttle_requests')
class TestPixivUser:
    """Pixiv 用户接口(真实请求 + 原始 JSON/HTML 核验, 样本动态取自 Session 用户及其关注列表)"""

    async def test_session_user_raw(self, session_user_sample: SimpleNamespace):
        from src.utils.pixiv_api import PixivCommon

        # Session 用户 uid 应与 cookie 推导的默认用户一致
        assert session_user_sample.api.uid == PixivCommon._get_default_user_id()
        _assert_user_raw(session_user_sample)

    async def test_query_session_user_full(self, session_user_sample: SimpleNamespace):
        await _assert_user_full(session_user_sample)

    async def test_following_users_raw(self, following_users_samples: SimpleNamespace):
        for sample in _require_following_samples(following_users_samples):
            _assert_user_raw(sample)

    async def test_following_users_full(self, following_users_samples: SimpleNamespace):
        for sample in _require_following_samples(following_users_samples):
            await _assert_user_full(sample)
            await asyncio.sleep(1)

    async def test_query_user_bookmarks(self):
        from src.utils.pixiv_api import PixivUser

        # 使用 cookie 对应的默认用户, 核验分页 offset/limit 生效
        api = PixivUser.init_default_user()
        page1 = await api.query_user_bookmarks(page=1)
        assert page1.error is False

        if page1.total > 48:
            await asyncio.sleep(1)
            page2 = await api.query_user_bookmarks(page=2)
            assert page2.error is False
            assert page2.total == page1.total
            assert not set(page1.illust_ids) & set(page2.illust_ids), 'page1 and page2 contents overlap'
        else:
            assert len(page1.illust_ids) == page1.total

    async def test_query_user_following_users(
            self,
            session_user_sample: SimpleNamespace,
            following_users_samples: SimpleNamespace,
    ):
        api: PixivUser = session_user_sample.api
        # 复用关注列表样本已抓取的原始响应, 不重复请求
        raw = following_users_samples.raw_following

        assert raw.get('error') is False, f'following users error: {raw.get("message")}'
        body = raw['body']
        assert isinstance(body['total'], int)
        assert body['total'] >= 0
        assert isinstance(body['users'], list)
        for item in body['users'][:5]:
            assert re.fullmatch(r'\d+', str(item['userId'])), f'illegal userId: {item["userId"]!r}'
            assert isinstance(item['userName'], str)
            assert item['userName'], 'userName is empty'
            assert isinstance(item['profileImageUrl'], str)

        # followUserTags 元素为标签名 str 列表
        assert isinstance(body.get('followUserTags'), list)
        for tag in body.get('followUserTags', []):
            assert isinstance(tag, str), f'unexpected followUserTags element type: {type(tag)}'

        result = await api.query_user_following_users()
        assert result.error is False
        assert result.body.total == body['total']
        assert [x.userId for x in result.body.users] == [str(x['userId']) for x in body['users']]
        assert result.body.followUserTags == body.get('followUserTags', [])

    async def test_search_user(self, following_users_samples: SimpleNamespace):
        from src.utils.pixiv_api import PixivUser
        from src.utils.pixiv_api.helper import PixivParser

        # 搜索关键词动态取首个关注用户的昵称
        if not following_users_samples.samples:
            pytest.skip('Session 用户关注列表为空, 无法确定搜索关键词')
        nick = following_users_samples.samples[0].raw_user['body']['name']

        # 抓取原始 HTML, 解析结果与独立基准逐项比对
        url = f'{PixivUser._get_root_url()}/search/users'
        content = await PixivUser.get_resource_as_text(url=url, params={'nick': nick, 's_mode': 's_usr', 'p': 1})
        assert '__next' in content, 'unexpected page content, maybe not logged in or page structure changed'

        gt = _gt_user_search_page(content)
        if not gt['users']:
            pytest.skip(f'搜索用户 {nick!r} 无结果, 跳过页面解析比对')

        parsed = await PixivParser.parse_user_searching_result_page(content=content)
        assert parsed.search_name == gt['title']
        assert parsed.count == gt['count']
        assert len(parsed.users) == len(gt['users']), (
            f'parsed user count {len(parsed.users)} != ground truth {len(gt["users"])}'
        )
        for user in parsed.users:
            assert user.user_id in gt['users'], f'user_id {user.user_id} not found in page /users/ links'
            assert user.user_name == gt['users'][user.user_id], (
                f'user_name mismatch for {user.user_id}: {user.user_name!r} != {gt["users"][user.user_id]!r}'
            )
            # 作品预览图核验: 与 HTML 中该用户卡片内的 img 一致(动态加载导致两边都为空也是合法结果)
            assert user.illusts_thumb_urls == gt['thumbs'].get(user.user_id, []), (
                f'thumb urls mismatch for {user.user_id}: {user.illusts_thumb_urls} != {gt["thumbs"].get(user.user_id)}'
            )


@requires_live
@pytest.mark.usefixtures('_throttle_requests')
class TestPixivision:
    """Pixivision 接口(真实请求 + 原始 HTML 核验)"""

    async def test_illustration_list(self, show_page: SimpleNamespace):
        gt = _gt_pixivision_show_page(show_page.content)
        assert gt, 'ground truth extraction found no cards, page structure changed?'

        parsed = show_page.parsed
        assert len(parsed.illustrations) == len(gt), (
            f'parsed count {len(parsed.illustrations)} != ground truth {len(gt)}'
        )
        for item, gt_item in zip(parsed.illustrations, gt):
            assert item.aid == gt_item['aid']
            assert item.title == gt_item['title']
            # 卡片 href 可能为相对或绝对形式, 用标准库独立合成期望 url(不依赖解析器的拼接实现)
            assert item.url == urljoin(show_page.root_url, gt_item['href'])
            assert item.thumbnail == gt_item['thumbnail']
            assert item.all_tags_id == [x['id'] for x in gt_item['tags']]
            assert [x.tag_url for x in item.tags] == [
                urljoin(show_page.root_url, x['href']) for x in gt_item['tags']
            ]

    async def test_article_artwork_type(self, article_pages_sample: list[SimpleNamespace]):
        # 取导览页首篇特辑, 同一份 HTML 上比对解析结果与独立基准
        page = article_pages_sample[0]
        parsed = page.parsed

        gt = _gt_pixivision_article_page(page.content)
        assert parsed.title == gt['title']
        assert parsed.eyecatch_image == gt['eyecatch']
        # description 核验内容忠实性(忽略换行/空白分隔差异)
        assert ''.join(parsed.description.split()) == ''.join(gt['description'].split())
        assert len(parsed.artwork_list) == len(gt['artworks']), (
            f'parsed artworks {len(parsed.artwork_list)} != ground truth {len(gt["artworks"])}'
        )
        for item, gt_item in zip(parsed.artwork_list, gt['artworks']):
            assert gt_item['pid'] is not None
            assert item.artwork_id == gt_item['pid']
            assert item.artwork_url == gt_item['url']
            assert item.artwork_title == gt_item['title']
            assert item.artwork_user == gt_item['user']
            assert item.image_url == gt_item['image']

    async def test_article_collection_type(self, article_pages_sample: list[SimpleNamespace]):
        from src.utils.pixiv_api import Pixivision

        # 合集型特辑动态取样: 导览页前 10 篇中首篇正文为特辑卡片合集的文章
        root_url = Pixivision._get_root_url()
        sample_page = None
        for page in article_pages_sample:
            if _gt_pixivision_article_page(page.content)['collections']:
                sample_page = page
                break
        if sample_page is None:
            pytest.skip('当前导览页前 10 篇特辑均非合集型')

        gt = _gt_pixivision_article_page(sample_page.content)
        assert gt['collections'], '样本页面中未找到合集卡片, 页面结构可能已变化'

        parsed = sample_page.parsed

        # 文章基础信息与文章级 tag 核验
        assert parsed.title == gt['title']
        # description 核验内容忠实性(忽略换行/空白分隔差异)
        assert ''.join(parsed.description.split()) == ''.join(gt['description'].split())
        # 文章级 tag 存在于源站页面, 空列表相等不能作为通过依据
        assert gt['tags'], '样本页面中未找到文章级标签, 页面结构可能已变化'
        assert [x.tag_id for x in parsed.tags_list] == [x['id'] for x in gt['tags']]
        assert [x.tag_name for x in parsed.tags_list] == [x['name'] for x in gt['tags']]
        assert [x.tag_url for x in parsed.tags_list] == [urljoin(root_url, x['href']) for x in gt['tags']]

        # 合集条目核验
        assert len(parsed.illustration_list) == len(gt['collections'])
        for sub, gt_sub in zip(parsed.illustration_list, gt['collections']):
            assert sub.aid == gt_sub['aid']
            assert sub.title == gt_sub['title']
            # 卡片 href 可能为相对或绝对形式, 用标准库独立合成期望 url(不依赖解析器的拼接实现)
            assert sub.url == urljoin(root_url, gt_sub['href'])
            assert sub.thumbnail == gt_sub['thumbnail']
            assert sub.all_tags_id == [x['id'] for x in gt_sub['tags']]
            assert sub.all_tags_name == [x['name'] for x in gt_sub['tags']]
            assert [x.tag_url for x in sub.tags] == [urljoin(root_url, x['href']) for x in gt_sub['tags']]

    async def test_download_eyecatch(self, article_pages_sample: list[SimpleNamespace]):
        from src.resource import TemporaryResource
        from src.utils.pixiv_api import Pixivision

        # 找一篇有头图的特辑并下载
        for page in article_pages_sample[:5]:
            if page.parsed.eyecatch_image is None:
                continue

            file = await Pixivision.download_article_eyecatch_image(
                article_data=page.parsed, save_folder=TemporaryResource('test_pixiv')
            )
            assert file.is_file, f'downloaded file not exists: {file}'
            assert file.file_size > 0, 'downloaded eyecatch image is empty'
            return

        pytest.skip('当前导览页前 5 篇特辑均无头图')


_PIXIVISION_ROOT_URL = 'https://www.pixivision.net'
"""离线用例使用的 pixivision 主域名"""

_PIXIVISION_THUMBNAIL_URL = 'https://i.pximg.net/c/540x540_70/img-master/img/example_thumbnail.png'
"""离线用例使用的卡片缩略图"""

_PIXIVISION_EYECATCH_URL = 'https://i.pximg.net/c/1200x630/img-master/img/example_eyecatch.png'
"""离线用例使用的文章头图"""


def _pixivision_href(path: str, *, absolute: bool) -> str:
    """按源站实际形式构造链接: absolute 为 True 时带域名(源站当前形式), 否则为以 / 开头的相对链接"""
    return f'{_PIXIVISION_ROOT_URL}{path}' if absolute else path


def _make_pixivision_card(
        *, article_href: str, title: str, tag_href: str, tag_name: str, spotlight: bool = False,
) -> str:
    """离线构造单张 pixivision 特辑卡片(导览页卡片与文章合集卡片共用同一 DOM 结构)"""
    card_class = '_article-card spotlight' if spotlight else '_article-card'
    return (
        f'<article class="{card_class}">'
        '<div>'
        f'<a href="{article_href}">'
        f'<div class="_thumbnail" style="background-image: url({_PIXIVISION_THUMBNAIL_URL})"></div>'
        '</a>'
        f'<h2 class="arc__title"><a href="{article_href}">{title}</a></h2>'
        '<ul class="_tag-list">'
        '<li class="tls__list-item-container">'
        f'<a href="{tag_href}" data-gtm-label="{tag_name}">{tag_name}</a>'
        '</li>'
        '</ul>'
        '</div>'
        '</article>'
    )


def _make_pixivision_show_page(
        *, article_absolute: bool = False, tag_absolute: bool = False, article_href: str | None = None,
) -> str:
    """离线构造 pixivision 导览页(单张特辑卡片)

    article_absolute / tag_absolute 分别控制文章与卡片标签 href 是否带域名(源站两种形式并存);
    article_href 用于覆盖文章标题链接, 以构造非法 href 负例
    """
    href = article_href
    if href is None:
        href = _pixivision_href('/zh/a/11826', absolute=article_absolute)
    card = _make_pixivision_card(
        article_href=href,
        title='离线导览特辑',
        tag_href=_pixivision_href('/zh/t/23', absolute=tag_absolute),
        tag_name='离线标签',
    )
    return f'<html><body><ul><li class="article-card-container">{card}</li></ul></body></html>'


def _make_pixivision_article_page(
        *, article_absolute: bool = False, tag_absolute: bool = False, tag_href: str | None = None,
) -> str:
    """离线构造 pixivision 特辑文章页(一张合集卡片 + 文章底部标签)

    article_absolute / tag_absolute 分别控制合集卡片的文章链接与标签 href 是否带域名;
    文章底部标签在两种形式下都保留源站实际的相对链接与 ul > li > a 结构, 以锁定混合链接形式;
    tag_href 用于覆盖合集卡片的标签链接, 以构造非法 href 负例
    """
    card_tag_href = tag_href
    if card_tag_href is None:
        card_tag_href = _pixivision_href('/zh/t/45', absolute=tag_absolute)
    card = _make_pixivision_card(
        article_href=_pixivision_href('/zh/a/11138', absolute=article_absolute),
        title='离线合集特辑',
        tag_href=card_tag_href,
        tag_name='离线合集标签',
        spotlight=True,
    )
    article_tag = (
        '<li class="tls__list-item-container">'
        '<a href="/zh/t/67" data-gtm-label="离线文章标签">离线文章标签</a>'
        '</li>'
    )
    return (
        '<html><body>'
        '<div class="_article-main">'
        '<article class="am__article-body-container">'
        '<header><h1 class="am__title">离线特辑文章</h1></header>'
        '<div><div class="_article-illust-eyecatch">'
        f'<img src="{_PIXIVISION_EYECATCH_URL}">'
        '</div></div>'
        '<div class="am__body"><div>'
        '<div class="am__description _medium-editor-text">离线特辑简介</div>'
        f'{card}'
        '</div></div>'
        '</article>'
        f'<div class="_tag-list-container"><ul class="_tag-list">{article_tag}</ul></div>'
        '</div>'
        '</body></html>'
    )


class TestPixivParser:
    """PixivParser 纯本地核验(无网络请求)"""

    def test_parse_pid_from_url(self):
        from src.utils.pixiv_api.helper import PixivParser

        # url 模式: 匹配完整 pixiv 链接
        assert PixivParser.parse_pid_from_url('https://www.pixiv.net/artworks/12345') == 12345
        assert PixivParser.parse_pid_from_url('https://www.pixiv.net/artworks/12345?utm_source=x') == 12345
        assert PixivParser.parse_pid_from_url('https://www.pixiv.net/artworks/12345/') == 12345
        assert PixivParser.parse_pid_from_url('https://www.pixiv.net/artworks/12345#comment') == 12345
        assert PixivParser.parse_pid_from_url('https://www.pixiv.net/i/12345') == 12345
        assert PixivParser.parse_pid_from_url('https://touch.pixiv.net/artworks/12345') == 12345
        assert PixivParser.parse_pid_from_url(
            'https://www.pixiv.net/member_illust.php?mode=medium&illust_id=678'
        ) == 678
        assert PixivParser.parse_pid_from_url(
            'https://www.pixiv.net/member_illust.php?illust_id=678&mode=m'
        ) == 678
        assert PixivParser.parse_pid_from_url(
            'https://www.pixiv.net/member_illust.php?mode=medium&illust_id=678#frag'
        ) == 678
        assert PixivParser.parse_pid_from_url('https://www.pixiv.net/users/12345') is None
        assert PixivParser.parse_pid_from_url('不是链接') is None
        # 域名边界: 形似域名不应识别
        assert PixivParser.parse_pid_from_url('https://evilpixiv.net/artworks/12345') is None
        assert PixivParser.parse_pid_from_url('https://pixiv.net.evil.com/artworks/12345') is None
        assert PixivParser.parse_pid_from_url(
            'https://www.pixiv.net.evil.com/member_illust.php?illust_id=678'
        ) is None

        # 文本模式: 匹配任何字符串中的 pixiv 链接
        assert PixivParser.parse_pid_from_url('看这个 https://www.pixiv.net/artworks/999 不错', url_mode=False) == 999
        assert PixivParser.parse_pid_from_url(
            '链接 https://www.pixiv.net/member_illust.php?mode=medium&illust_id=111', url_mode=False
        ) == 111
        assert PixivParser.parse_pid_from_url('没有链接', url_mode=False) is None
        assert PixivParser.parse_pid_from_url(
            '看这个 https://evilpixiv.net/artworks/999 不是 pixiv 链接', url_mode=False
        ) is None

    @pytest.mark.parametrize(
        ('article_absolute', 'tag_absolute'),
        [
            pytest.param(False, False, id='relative'),
            pytest.param(True, True, id='absolute'),
            pytest.param(False, True, id='article_relative_tag_absolute'),
        ],
    )
    async def test_parse_pixivision_show_page_href_forms(self, article_absolute: bool, tag_absolute: bool):
        from src.utils.pixiv_api.helper import PixivParser

        # 文章与标签 href 的绝对/相对形式各自独立生效: 均应解析出相同 id 并合成唯一域名的绝对 URL
        content = _make_pixivision_show_page(article_absolute=article_absolute, tag_absolute=tag_absolute)

        parsed = await PixivParser.parse_pixivision_show_page(
            content=content, root_url=_PIXIVISION_ROOT_URL
        )
        assert len(parsed.illustrations) == 1
        item = parsed.illustrations[0]
        assert item.aid == '11826'
        assert item.url == 'https://www.pixivision.net/zh/a/11826'
        assert item.thumbnail == _PIXIVISION_THUMBNAIL_URL
        assert item.all_tags_id == ['23']
        assert [x.tag_url for x in item.tags] == ['https://www.pixivision.net/zh/t/23']

    @pytest.mark.parametrize(
        ('article_absolute', 'tag_absolute'),
        [
            pytest.param(False, False, id='relative'),
            pytest.param(True, True, id='absolute'),
            pytest.param(False, True, id='article_relative_tag_absolute'),
        ],
    )
    async def test_parse_pixivision_article_page_href_forms(self, article_absolute: bool, tag_absolute: bool):
        from src.utils.pixiv_api.helper import PixivParser

        # 合集卡片的文章与标签链接各自兼容相对/绝对及混合形式; 文章级标签为相对链接且在 li 内, 不得为空
        content = _make_pixivision_article_page(article_absolute=article_absolute, tag_absolute=tag_absolute)

        parsed = await PixivParser.parse_pixivision_article_page(
            content=content, root_url=_PIXIVISION_ROOT_URL
        )
        assert parsed.title == '离线特辑文章'
        assert parsed.eyecatch_image == _PIXIVISION_EYECATCH_URL

        assert len(parsed.illustration_list) == 1
        collection = parsed.illustration_list[0]
        assert collection.aid == '11138'
        assert collection.url == 'https://www.pixivision.net/zh/a/11138'
        assert collection.all_tags_id == ['45']
        assert [x.tag_url for x in collection.tags] == ['https://www.pixivision.net/zh/t/45']

        assert parsed.tags_list, 'article level tags should not be empty'
        assert [x.tag_id for x in parsed.tags_list] == ['67']
        assert [x.tag_name for x in parsed.tags_list] == ['离线文章标签']
        assert [x.tag_url for x in parsed.tags_list] == ['https://www.pixivision.net/zh/t/67']

    async def test_parse_pixivision_show_page_invalid_href(self):
        from src.utils.pixiv_api.helper import PixivParser

        # 非文章路径应明确失败, 不得把整串 href 当作 aid 返回
        content = _make_pixivision_show_page(article_href='/zh/c/illustration')

        with pytest.raises(ValueError, match='cannot parse article id from href'):
            await PixivParser.parse_pixivision_show_page(content=content, root_url=_PIXIVISION_ROOT_URL)

    async def test_parse_pixivision_article_page_invalid_tag_href(self):
        from src.utils.pixiv_api.helper import PixivParser

        # 合集卡片的标签链接不是标签路径时应明确失败, 不得把整串 href 当作 tag_id 或拼进 tag_url
        content = _make_pixivision_article_page(tag_href='/zh/c/illustration')

        with pytest.raises(ValueError, match='tag'):
            await PixivParser.parse_pixivision_article_page(content=content, root_url=_PIXIVISION_ROOT_URL)


def _make_ranking(page: int, ranks: list[int]):
    """离线构造 PixivRanking 模型(仅 page/rank 有实际意义, 其余字段为占位值)"""
    from src.utils.pixiv_api.model import PixivRanking

    contents = [
        {
            'title': f'title_{rank}',
            'date': '2026-09-23T00:00:00+09:00',
            'tags': [],
            'url': 'https://i.pximg.net/example.jpg',
            'illust_id': str(100000 + rank),
            'illust_type': '0',
            'illust_book_style': '0',
            'illust_page_count': '1',
            'width': 1000,
            'height': 1000,
            'user_id': '1',
            'user_name': 'user',
            'profile_img': 'https://i.pximg.net/profile.jpg',
            'rank': rank,
            'yes_rank': 0,
            'rating_count': 0,
            'view_count': 0,
            'illust_upload_timestamp': 1700000000,
            'attr': 'original',
            'is_masked': False,
            'is_bookmarked': False,
            'bookmarkable': True,
        }
        for rank in ranks
    ]
    return PixivRanking.model_validate({
        'content': 'illust',
        'contents': contents,
        'mode': 'daily',
        'page': page,
        'date': '20260923',
        'date_range_text': '',
        'prev': page > 1,
        'prev_date': False,
        'next': True,
        'next_date': False,
        'rank_total': 230,
    })


def _make_recommend(illust_ids: list[str | int], *, error: bool = False, message: str = ''):
    """离线构造 PixivIllustRecommend 模型(仅 id 有实际意义, 其余字段为占位值)"""
    from src.utils.pixiv_api.model import PixivIllustRecommend

    illusts = [
        {
            'id': pid,
            'title': f'title_{pid}',
            'illustType': 0,
            'aiType': 0,
            'xRestrict': 0,
            'restrict': 0,
            'description': '',
            'userId': '1',
            'userName': 'user',
            'width': 1000,
            'height': 1000,
            'pageCount': 1,
            'isBookmarkable': True,
        }
        for pid in illust_ids
    ]
    return PixivIllustRecommend.model_validate({
        'body': {'illusts': illusts, 'nextIds': []},
        'error': error,
        'message': message,
    })


def _make_illust_data_raw(pid: str, *, upload_date: str, reupload_date: str | None = None) -> dict:
    """离线构造详情接口原始响应(仅 id 与发布相关时间有实际意义, 其余字段为占位值)

    reupload_date 不为 None 时注入 reuploadDate 键(空串亦注入, 用于覆盖回退分支)
    """
    body = {
        'id': pid,
        'illustId': pid,
        'title': f'title_{pid}',
        'illustTitle': f'title_{pid}',
        'illustComment': '',
        'illustType': 0,
        'aiType': 0,
        'xRestrict': 0,
        'restrict': 0,
        'description': '',
        'tags': {'tags': []},
        'urls': dict.fromkeys(('mini', 'thumb', 'small', 'regular', 'original'), 'https://i.pximg.net/example.jpg'),
        'userId': '1',
        'userAccount': 'user',
        'userName': 'user',
        'width': 1000,
        'height': 1000,
        'pageCount': 1,
        'isBookmarkable': True,
        'bookmarkCount': 0,
        'likeCount': 0,
        'commentCount': 0,
        'responseCount': 0,
        'viewCount': 0,
        'isOriginal': False,
        'isUnlisted': False,
        'isLoginOnly': False,
        'createDate': upload_date,
        'uploadDate': upload_date,
    }
    if reupload_date is not None:
        body['reuploadDate'] = reupload_date
    return {'error': False, 'message': '', 'body': body}


def _make_illust_pages_raw() -> dict:
    """离线构造多页接口原始响应(单页, 仅结构有实际意义)"""
    return {
        'error': False,
        'message': '',
        'body': [
            {
                'urls': dict.fromkeys(
                    ('thumb_mini', 'small', 'regular', 'original'), 'https://i.pximg.net/example.jpg'
                ),
                'width': 1000,
                'height': 1000,
            }
        ],
    }


def _make_collection_item(cid: str | int) -> dict:
    """离线构造珍藏册条目(完整覆盖详情模型所需字段)"""
    return {
        'id': cid,
        'title': f'collection_{cid}',
        'xRestrict': 0,
        'tags': ['tag'],
        'userId': '1',
        'userName': 'user',
        'profileImageUrl': 'https://i.pximg.net/profile.jpg',
        'thumbnailImageUrl': 'https://i.pximg.net/collection.jpg',
        'isBookmarkable': True,
        'bookmarkData': None,
        'status': 'published',
        'language': 'zh',
        'visibilityScope': 0,
        'commentOff': False,
        'isSpoiler': False,
        'bookmarkCount': 0,
        'viewCount': 0,
        'citedDataHash': 'hash',
        'publishedDateTime': '2026-12-01T00:00:00+09:00',
    }


def _make_collection_illust(pid: str | int) -> dict:
    """离线构造珍藏册作品缩略图条目"""
    return {
        'id': pid,
        'title': f'illust_{pid}',
        'illustType': 0,
        'aiType': 0,
        'xRestrict': 0,
        'restrict': 0,
        'description': '',
        'tags': [],
        'userId': '1',
        'userName': 'user',
        'pixivId': 'user',
        'profileImageUrl': 'https://i.pximg.net/profile.jpg',
        'width': 1000,
        'height': 1000,
        'pageCount': 1,
        'isBookmarkable': True,
        'bookmarkData': None,
        'alt': None,
        'isUnlisted': False,
        'isMasked': False,
        'visibilityScope': 0,
        'url': f'https://www.pixiv.net/artworks/{pid}',
        'urls': {
            '250x250': f'https://i.pximg.net/{pid}/250.jpg',
            '360x360': f'https://i.pximg.net/{pid}/360.jpg',
            '540x540': f'https://i.pximg.net/{pid}/540.jpg',
            '1200x1200': f'https://i.pximg.net/{pid}/1200.jpg',
        },
        'createDate': '2026-12-01T00:00:00+09:00',
        'updateDate': '2026-12-01T00:00:00+09:00',
    }


def _make_collection_tile(work_id: str | int, work_type: str | None = 'illust') -> dict:
    """离线构造作品 tile, work_type=None 时可表示非作品 tile"""
    return {
        'id': f'tile_{work_type}_{work_id}',
        'layout': {'position': {'x': 0, 'y': 0}, 'size': {'x': 1, 'y': 1}},
        'status': 'published',
        'type': 'work' if work_type is not None else 'text',
        'workType': work_type,
        'workId': str(work_id) if work_type is not None else None,
    }


def _make_collection_raw(
        collection_id: str | int = '9001', *, error: bool = False, message: str = '',
) -> dict:
    """离线构造珍藏册详情响应(默认无作品, 用于接口行为核验)"""
    collection = _make_collection_item(collection_id)
    return {
        'error': error,
        'message': message,
        'body': {
            'tagTranslation': {},
            'thumbnails': {'illust': [], 'collection': [collection]},
            'users': [],
            'data': {
                'detail': {
                    'tags': {
                        'authorId': '1',
                        'isLocked': False,
                        'tags': [],
                        'writable': False,
                        'success': True,
                    },
                    'tiles': [],
                },
                'userCollections': {str(collection_id): collection},
            },
        },
    }


def _make_top_collections_raw(*, error: bool = False, message: str = '') -> dict:
    """离线构造珍藏册首页响应(默认推荐列表为空)"""
    return {
        'error': error,
        'message': message,
        'body': {
            'thumbnails': {'illust': [], 'collection': [_make_collection_item('9001')]},
            'page': {
                'myCollectionIds': [],
                'recommendCollectionIds': [],
                'everyoneCollectionIds': [],
                'tagRecommendCollectionIds': [],
            },
        },
    }


class TestPixivCommonOffline:
    """Pixiv 通用接口兼容性离线核验"""

    async def test_search_legacy_lang_keyword(self, monkeypatch: pytest.MonkeyPatch):
        # 保留既有 lang_ 关键字参数, 避免与珍藏册功能无关的公开签名破坏
        from src.utils.pixiv_api import PixivCommon

        async def _fake_get_json(cls, url: str, params: Any = None) -> Any:
            return {'error': False, 'message': '', 'body': {}}

        monkeypatch.setattr(PixivCommon, '_get_resource_as_json', classmethod(_fake_get_json))
        result = await PixivCommon.search(word='tag', lang_='zh')
        assert result.error is False


class TestPixivCollectionOffline:
    """Pixiv 珍藏册接口离线核验(monkeypatch JSON 传输边界, 无网络请求)"""

    @staticmethod
    def _patch_request(monkeypatch: pytest.MonkeyPatch, response: dict) -> list[tuple[str, Any]]:
        from src.utils.pixiv_api import PixivCommon

        calls = []

        async def _fake_get_json(cls, url: str, params: Any = None) -> Any:
            calls.append((url, params))
            return response

        monkeypatch.setattr(PixivCommon, '_get_resource_as_json', classmethod(_fake_get_json))
        return calls

    @pytest.mark.parametrize('body', [None, {}, {'thumbnails': {'illust': []}}], ids=['null', 'empty', 'missing_data'])
    async def test_fetch_collection_sample_does_not_skip_malformed_success(
            self, monkeypatch: pytest.MonkeyPatch, body: Any,
    ):
        # 成功标记下的结构缺失属于接口兼容性异常, 不得作为空珍藏册跳过
        raw = {'error': False, 'message': '', 'body': body}

        async def _fake_get_json(url: str, params: Any = None) -> Any:
            return raw

        monkeypatch.setattr(
            'tests.test_003_web.test_006_pixiv_api.throttled_get_json', _fake_get_json
        )
        sample = await _fetch_collection_sample(['9001'])
        assert sample is not None
        assert sample.cid == '9001'
        assert sample.raw is raw

    async def test_query_collection(self, monkeypatch: pytest.MonkeyPatch):
        # 成功响应应解析为公开模型, 并请求带语言参数的指定珍藏册 URL
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivCollection

        calls = self._patch_request(monkeypatch, _make_collection_raw(collection_id=9001))
        result = await PixivCommon.query_collection('9001', lang='en')

        assert isinstance(result, PixivCollection)
        assert result.collection_detail.id == '9001'
        assert calls == [('https://www.pixiv.net/ajax/collection/9001', {'lang': 'en'})]

    async def test_query_top_collections(self, monkeypatch: pytest.MonkeyPatch):
        # 首页成功响应应保留推荐 ID, 并请求带语言参数的珍藏册首页 URL
        from src.utils.pixiv_api import PixivCommon
        from src.utils.pixiv_api.model import PixivTopCollections

        raw = _make_top_collections_raw()
        raw['body']['page']['recommendCollectionIds'] = ['9001', '9002']
        calls = self._patch_request(monkeypatch, raw)
        result = await PixivCommon.query_top_collections(lang='en')

        assert isinstance(result, PixivTopCollections)
        assert result.body.page.recommendCollectionIds == ['9001', '9002']
        assert calls == [('https://www.pixiv.net/ajax/top/collection', {'lang': 'en'})]

    async def test_query_collection_api_error(self, monkeypatch: pytest.MonkeyPatch):
        # 接口返回业务错误时应转换为模块统一异常, 不得将 error 模型作为成功结果返回
        from src.exception import WebSourceException
        from src.utils.pixiv_api import PixivCommon

        self._patch_request(
            monkeypatch, _make_collection_raw(error=True, message='collection unavailable')
        )
        with pytest.raises(WebSourceException) as exc_info:
            await PixivCommon.query_collection('9001')

        assert exc_info.value.status_code == 400
        assert 'Query collection failed' in exc_info.value.message
        assert 'collection unavailable' in exc_info.value.message

    async def test_query_top_collections_api_error(self, monkeypatch: pytest.MonkeyPatch):
        # 首页接口与详情接口遵循相同的业务错误转换约定
        from src.exception import WebSourceException
        from src.utils.pixiv_api import PixivCommon

        self._patch_request(
            monkeypatch, _make_top_collections_raw(error=True, message='top collections unavailable')
        )
        with pytest.raises(WebSourceException) as exc_info:
            await PixivCommon.query_top_collections()

        assert exc_info.value.status_code == 400
        assert 'Query top collections failed' in exc_info.value.message
        assert 'top collections unavailable' in exc_info.value.message


class TestPixivModel:
    """数据模型纯本地核验(无网络请求)"""

    def test_get_ranking_full_page(self):
        # 整页(50 条): 页内首末名次可取, 页外及非法名次抛出
        ranking = _make_ranking(page=2, ranks=list(range(51, 101)))
        assert ranking.get_ranking(51).rank == 51
        assert ranking.get_ranking(100).rank == 100
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking.get_ranking(50)
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking.get_ranking(101)
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking.get_ranking(0)
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking.get_ranking(-1)

    def test_get_ranking_partial_last_page(self):
        # 末页不足整页(30 条, 名次 201-230): 以页内首条目 rank 为基准定位
        ranking = _make_ranking(page=5, ranks=list(range(201, 231)))
        assert ranking.get_ranking(201).rank == 201
        assert ranking.get_ranking(230).rank == 230
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking.get_ranking(200)
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking.get_ranking(231)

    def test_get_ranking_empty_contents(self):
        ranking = _make_ranking(page=1, ranks=[])
        with pytest.raises(ValueError, match='Ranking num not in this page'):
            ranking.get_ranking(1)

    def test_illust_recommend_illust_ids(self):
        # 多个作品: 保序返回, 与 body.illusts 逐项一致, 元素均为 str
        recommend = _make_recommend(['1001', '1002', '1003'])
        assert recommend.illust_ids == ['1001', '1002', '1003']
        assert recommend.illust_ids == [x.id for x in recommend.body.illusts]
        assert all(isinstance(x, str) for x in recommend.illust_ids)

    def test_illust_recommend_illust_ids_coerce_numeric_id(self):
        # 接口返回数字型 id: 由 coerce_numbers_to_str 统一转为 str
        recommend = _make_recommend([1001, 1002])
        assert recommend.illust_ids == ['1001', '1002']
        assert all(isinstance(x, str) for x in recommend.illust_ids)

    def test_illust_recommend_illust_ids_empty_and_error(self):
        # 空推荐与 error 响应(body 为空)均返回空列表而非抛出异常, 与 PixivBookmark.illust_ids 惯例一致
        assert _make_recommend([]).illust_ids == []
        assert _make_recommend([], error=True, message='not found').illust_ids == []

    def test_illust_data_date_fields(self):
        from src.utils.pixiv_api.model import PixivIllustData

        # createDate/uploadDate 保留原值, reuploadDate 缺省为 None
        raw = _make_illust_data_raw('12345', upload_date='2020-02-12T01:00:00+00:00')
        data = PixivIllustData.model_validate(raw)
        assert data.body.createDate == '2020-02-12T01:00:00+00:00'
        assert data.body.uploadDate == '2020-02-12T01:00:00+00:00'
        assert data.body.reuploadDate is None

        # 传入 reuploadDate 时保留
        raw_reupload = _make_illust_data_raw(
            '12345', upload_date='2020-02-12T01:00:00+00:00', reupload_date='2021-03-01T12:00:00+09:00'
        )
        data_reupload = PixivIllustData.model_validate(raw_reupload)
        assert data_reupload.body.reuploadDate == '2021-03-01T12:00:00+09:00'

    def test_collection_illust_ids_preserve_thumbnail_order(self):
        # 返回顺序必须对应源站缩略图列表, 集合相等校验不得改变公开结果顺序
        from src.utils.pixiv_api.model import PixivCollection

        raw = _make_collection_raw()
        raw['body']['thumbnails']['illust'] = [
            _make_collection_illust(pid) for pid in ('3001', '1002', '2003')
        ]
        raw['body']['data']['detail']['tiles'] = [
            _make_collection_tile(pid) for pid in ('2003', '3001', '1002')
        ]

        collection = PixivCollection.model_validate(raw)
        assert collection.collection_illust_ids == ['3001', '1002', '2003']

    def test_collection_detail(self):
        # 数字型珍藏册 ID 应字符串化, 详情属性返回唯一的珍藏册条目
        from src.utils.pixiv_api.model import PixivCollection

        collection = PixivCollection.model_validate(_make_collection_raw(collection_id=9001))
        assert collection.collection_detail.id == '9001'
        assert collection.collection_detail.title == 'collection_9001'
        assert collection.collection_detail.thumbnailImageUrl == 'https://i.pximg.net/collection.jpg'

    def test_collection_tag_romaji_optional(self):
        # 真实接口允许标签 romaji 为 null, 同时也应保留非空 romanization
        from src.utils.pixiv_api.model import PixivCollection

        raw = _make_collection_raw()
        raw['body']['data']['detail']['tags']['tags'] = [
            {'tag': 'tag_null', 'locked': False, 'deletable': False, 'userId': '1', 'romaji': None},
            {'tag': 'tag_text', 'locked': False, 'deletable': False, 'userId': '1', 'romaji': 'romanized'},
        ]
        collection = PixivCollection.model_validate(raw)
        assert [x.romaji for x in collection.body.data.detail.tags.tags] == [None, 'romanized']

    @pytest.mark.parametrize('collection_count', [0, 2], ids=['empty', 'multiple'])
    def test_collection_detail_rejects_ambiguous_thumbnails(self, collection_count: int):
        # 详情无法对应唯一珍藏册时应明确失败, 不得任意取第一项或返回空
        from src.utils.pixiv_api.model import PixivCollection

        raw = _make_collection_raw()
        raw['body']['thumbnails']['collection'] = [
            _make_collection_item(9001 + index) for index in range(collection_count)
        ]
        collection = PixivCollection.model_validate(raw)
        with pytest.raises(ValueError, match='Invalid collection detail'):
            _ = collection.collection_detail

    def test_collection_illust_field_mapping(self):
        # 珍藏册作品 ID 与四档数字别名 URL 均应映射到公开模型字段
        from src.utils.pixiv_api.model import PixivCollection

        raw = _make_collection_raw()
        raw['body']['thumbnails']['illust'] = [_make_collection_illust(3001)]
        raw['body']['data']['detail']['tiles'] = [_make_collection_tile(3001)]
        collection = PixivCollection.model_validate(raw)

        illust = collection.body.thumbnails.illust[0]
        assert illust.id == '3001'
        assert illust.urls.type_250x250 == 'https://i.pximg.net/3001/250.jpg'
        assert illust.urls.type_360x360 == 'https://i.pximg.net/3001/360.jpg'
        assert illust.urls.type_540x540 == 'https://i.pximg.net/3001/540.jpg'
        assert illust.urls.type_1200x1200 == 'https://i.pximg.net/3001/1200.jpg'

    def test_collection_illust_ids_empty(self):
        # 无作品 tile 且无作品缩略图是合法空珍藏册
        from src.utils.pixiv_api.model import PixivCollection

        collection = PixivCollection.model_validate(_make_collection_raw())
        assert collection.collection_illust_ids == []

    def test_collection_illust_ids_ignore_non_illust_tiles(self):
        # 文本和非 illust 作品 tile 不参与插画 ID 的集合一致性校验
        from src.utils.pixiv_api.model import PixivCollection

        raw = _make_collection_raw()
        raw['body']['thumbnails']['illust'] = [_make_collection_illust(1002)]
        raw['body']['data']['detail']['tiles'] = [
            _make_collection_tile(1002),
            _make_collection_tile(9999, work_type='novel'),
            _make_collection_tile('text', work_type=None),
        ]
        collection = PixivCollection.model_validate(raw)
        assert collection.collection_illust_ids == ['1002']

    @pytest.mark.parametrize(
        ('tile_ids', 'thumbnail_ids'),
        [
            pytest.param(['1001'], [], id='missing_thumbnail'),
            pytest.param([], ['1001'], id='missing_tile'),
        ],
    )
    def test_collection_illust_ids_reject_mismatch(self, tile_ids: list[str], thumbnail_ids: list[str]):
        # tile 与缩略图覆盖的作品集合不一致时表示响应不完整, 应明确失败
        from src.utils.pixiv_api.model import PixivCollection

        raw = _make_collection_raw()
        raw['body']['data']['detail']['tiles'] = [_make_collection_tile(pid) for pid in tile_ids]
        raw['body']['thumbnails']['illust'] = [_make_collection_illust(pid) for pid in thumbnail_ids]
        collection = PixivCollection.model_validate(raw)
        with pytest.raises(ValueError, match='Invalid collection illust ids'):
            _ = collection.collection_illust_ids

    def test_top_collections_field_mapping(self):
        # 首页普通推荐与标签推荐均保留源站顺序, 数字 ID 统一转换为字符串
        from src.utils.pixiv_api.model import PixivTopCollections

        raw = _make_top_collections_raw()
        raw['body']['page'] = {
            'myCollectionIds': [9001],
            'recommendCollectionIds': ['9002', 9003],
            'everyoneCollectionIds': [9004, '9005'],
            'tagRecommendCollectionIds': [{'tag': 'tag', 'ids': [9006, '9007']}],
        }
        result = PixivTopCollections.model_validate(raw)

        assert result.body.thumbnails.collection[0].id == '9001'
        assert result.body.page.myCollectionIds == ['9001']
        assert result.body.page.recommendCollectionIds == ['9002', '9003']
        assert result.body.page.everyoneCollectionIds == ['9004', '9005']
        assert len(result.body.page.tagRecommendCollectionIds) == 1
        tag_recommend = result.body.page.tagRecommendCollectionIds[0]
        assert tag_recommend.tag == 'tag'
        assert tag_recommend.ids == ['9006', '9007']

    def test_user_profile_empty_collections(self):
        # profile 接口的空珍藏册列表与其他作品索引一样归一化为空字典
        from src.utils.pixiv_api.model import PixivUserProfile

        profile = PixivUserProfile.model_validate({
            'error': False,
            'message': '',
            'body': {'illusts': [], 'manga': [], 'novels': [], 'collections': []},
        })
        assert profile.body.collections == {}

    def test_user_profile_collection_mapping(self):
        # profile 中的有效珍藏册与空占位均应保留, 有效条目按共有模型解析
        from src.utils.pixiv_api.model import PixivUserProfile

        profile = PixivUserProfile.model_validate({
            'error': False,
            'message': '',
            'body': {
                'illusts': [],
                'manga': [],
                'novels': [],
                'collections': {'9001': _make_collection_item(9001), '9002': None},
            },
        })
        assert set(profile.body.collections) == {'9001', '9002'}
        collection = profile.body.collections['9001']
        assert collection is not None
        assert collection.id == '9001'
        assert collection.title == 'collection_9001'
        assert profile.body.collections['9002'] is None
