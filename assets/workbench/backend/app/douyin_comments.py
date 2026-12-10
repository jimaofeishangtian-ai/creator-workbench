"""Read a single page of Douyin comments through an explicitly selected provider."""

from .douyin_cli import DouyinError, mapping, normalize_comments, video_id
from .providers import TaskError, TikHub


def read_comments(store, cli, identity, *, use_tikhub=False):
    identity = video_id(identity)
    if use_tikhub:
        reply = TikHub(store).public_comments(identity)
        data = mapping(reply.get("data"))
        return {**normalize_comments(data, identity), "source": "TikHub · 公开评论"}
    try:
        return {**cli.comments(identity, count=30), "source": "抖音开放 CLI"}
    except DouyinError as exc:
        if not exc.api_retired:
            raise
        raise TaskError("douyin_comments_retired", "抖音官方评论读取接口已下线。公开作品可切换为 TikHub 读取，费用计入数据预算。") from exc
