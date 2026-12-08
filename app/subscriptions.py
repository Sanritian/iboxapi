import asyncio

from app.network import detection_error, fetch_subscription
from app.tvbox import config_parts, decode_subscription, import_live_source, import_source, split_live_sources, subscription_package_urls


async def read_subscription(url):
    content, effective_url = await fetch_subscription(url)
    config = await asyncio.to_thread(decode_subscription, content)
    return subscription_package_urls(config, effective_url)


def has_importable_sources(config):
    sites, globals_, single_feed = config_parts(config)
    lives, _, live_backup = split_live_sources(config, globals_, single_feed)
    if not single_feed:
        raise ValueError("地址未返回 TVBox 单仓配置")
    for index, site in enumerate(sites, 1):
        try:
            import_source(site, index, single_feed)
            return True
        except ValueError:
            continue
    for live in lives:
        try:
            entry, _ = import_live_source(live, live_backup)
            if entry.get("url") or entry.get("channels"):
                return True
        except ValueError:
            continue
    return False


async def check_link(database, slots, row):
    async with slots:
        try:
            config = await read_subscription(row["url"])
            if not await asyncio.to_thread(has_importable_sources, config):
                raise ValueError("配置中没有可导入的源")
            status, detail = "ready", "可读取 TVBox 配置"
        except Exception as error:
            status, detail = "failed", detection_error(error).removeprefix("检测失败：")
    with database.connect() as connection:
        connection.execute("UPDATE subscription_links SET status=?, detail=?, checked_at=CURRENT_TIMESTAMP WHERE id=?", (status, detail, row["id"]))


async def monitor_links(database, slots, wake):
    while True:
        wake.clear()
        with database.connect() as connection:
            due = connection.execute("""
                SELECT id, url FROM subscription_links
                WHERE checked_at IS NULL OR checked_at <= datetime('now', '-6 hours')
                ORDER BY checked_at, id LIMIT 2
            """).fetchall()
        if due:
            await asyncio.gather(*(check_link(database, slots, row) for row in due))
        else:
            try:
                await asyncio.wait_for(wake.wait(), timeout=60)
            except TimeoutError:
                pass
