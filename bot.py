import discord
import asyncio
import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from openai import OpenAI

# ── Config (loaded from environment variables) ────────────────────────────────
BOT_TOKEN    = os.environ["DISCORD_BOT_TOKEN"]
CHANNEL_ID   = int(os.environ["DISCORD_CHANNEL_ID"])
LOG_FILE     = os.environ.get("LOG_FILE", "/app/time_log.json")
INTERVAL     = 15 * 60   # 15 minutes in seconds
SUMMARY_HOUR = 21        # 9 PM CST auto-summary
TZ           = ZoneInfo("America/Chicago")  # CST/CDT

# ── OpenAI ────────────────────────────────────────────────────────────────────
ai = OpenAI()  # reads OPENAI_API_KEY from env automatically

# ── Helpers ───────────────────────────────────────────────────────────────────
def now_cst():
    return datetime.now(TZ)

def load_log():
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, "r") as f:
            return json.load(f)
    return []

def save_log(log):
    with open(LOG_FILE, "w") as f:
        json.dump(log, f, indent=2)

def append_entry(activity: str):
    log = load_log()
    log.append({
        "timestamp": now_cst().isoformat(),
        "activity": activity.strip()
    })
    save_log(log)

def get_entries_since(hours: int = 24):
    log = load_log()
    cutoff = now_cst() - timedelta(hours=hours)
    return [
        e for e in log
        if datetime.fromisoformat(e["timestamp"]) >= cutoff
    ]

def ai_summary(entries, period="today"):
    if not entries:
        return "No entries logged yet."
    lines = "\n".join(f"[{e['timestamp']}] {e['activity']}" for e in entries)
    prompt = (
        f"You are a brutally honest productivity coach. "
        f"Here is a time log for {period}:\n\n{lines}\n\n"
        f"1. Summarize what the person spent most of their time on.\n"
        f"2. Identify time wasters or low-value activities.\n"
        f"3. Identify high-value activities they should double down on.\n"
        f"4. Give 2-3 specific, actionable improvements for tomorrow.\n"
        f"Keep it concise, direct, and no fluff."
    )
    resp = ai.chat.completions.create(
        model="gpt-4.1-mini",
        messages=[{"role": "user", "content": prompt}]
    )
    return resp.choices[0].message.content

# ── Bot ───────────────────────────────────────────────────────────────────────
intents = discord.Intents.default()
intents.message_content = True

class TimeTrackerBot(discord.Client):
    def __init__(self):
        super().__init__(
            intents=intents,
            heartbeat_timeout=60.0,
        )
        self.waiting_for_reply = False

    async def setup_hook(self):
        self.loop.create_task(self.prompt_loop())
        self.loop.create_task(self.daily_summary_loop())

    async def on_ready(self):
        t = now_cst().strftime("%I:%M %p CST")
        print(f"✅ Connected as {self.user} at {t}", flush=True)
        try:
            channel = await self.fetch_channel(CHANNEL_ID)
            await channel.send(
                f"✅ **Time Tracker is live!** ({t})\n\n"
                "Every **15 minutes** I'll ask what you're working on. Just reply.\n\n"
                "**Commands:**\n"
                "`/summary` — AI breakdown of today\n"
                "`/weeksummary` — AI breakdown of this week\n"
                "`/log` — Raw log for today\n"
                "`/clearlog` — Clear the log\n"
            )
            print("Welcome message sent.", flush=True)
        except Exception as e:
            print(f"on_ready error: {e}", flush=True)

    async def on_disconnect(self):
        print(f"⚠️ Disconnected at {now_cst().isoformat()}", flush=True)

    async def on_resumed(self):
        print(f"🔄 Reconnected at {now_cst().isoformat()}", flush=True)

    async def on_message(self, message):
        if message.author == self.user:
            return
        if message.channel.id != CHANNEL_ID:
            return

        content = message.content.strip()

        if content.lower() == "/summary":
            entries = get_entries_since(hours=24)
            await message.channel.send("⏳ Generating your daily summary...")
            summary = ai_summary(entries, period="today")
            await message.channel.send(f"📊 **Daily Summary**\n\n{summary}")
            return

        if content.lower() == "/weeksummary":
            entries = get_entries_since(hours=7 * 24)
            await message.channel.send("⏳ Generating your weekly summary...")
            summary = ai_summary(entries, period="this week")
            await message.channel.send(f"📊 **Weekly Summary**\n\n{summary}")
            return

        if content.lower() == "/log":
            entries = get_entries_since(hours=24)
            if not entries:
                await message.channel.send("No entries logged in the last 24 hours.")
                return
            lines = "\n".join(
                f"`{datetime.fromisoformat(e['timestamp']).strftime('%I:%M %p')}` — {e['activity']}"
                for e in entries
            )
            await message.channel.send(f"📋 **Today's Log**\n\n{lines}")
            return

        if content.lower() == "/clearlog":
            save_log([])
            await message.channel.send("🗑️ Log cleared.")
            return

        if not content.startswith("/"):
            append_entry(content)
            await message.add_reaction("✅")
            self.waiting_for_reply = False

    async def prompt_loop(self):
        await self.wait_until_ready()
        await asyncio.sleep(INTERVAL)
        while not self.is_closed():
            try:
                channel = await self.fetch_channel(CHANNEL_ID)
                t = now_cst().strftime("%I:%M %p")
                await channel.send(
                    f"⏰ **{t} CST** — What are you working on right now? "
                    f"(or what did you just finish in the last 15 min?)"
                )
                self.waiting_for_reply = True
                print(f"Prompt sent at {t}", flush=True)
            except Exception as e:
                print(f"Prompt loop error: {e}", flush=True)
            await asyncio.sleep(INTERVAL)

    async def daily_summary_loop(self):
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                n = now_cst()
                target = n.replace(hour=SUMMARY_HOUR, minute=0, second=0, microsecond=0)
                if n >= target:
                    target += timedelta(days=1)
                wait_secs = (target - n).total_seconds()
                print(f"Daily summary scheduled in {wait_secs/3600:.1f}h", flush=True)
                await asyncio.sleep(wait_secs)

                channel = await self.fetch_channel(CHANNEL_ID)
                entries = get_entries_since(hours=24)
                await channel.send("🌙 **End-of-Day Summary incoming...**")
                summary = ai_summary(entries, period="today")
                await channel.send(f"📊 **Daily Summary**\n\n{summary}")
            except Exception as e:
                print(f"Summary loop error: {e}", flush=True)
                await asyncio.sleep(60)

# ── Entry point with auto-restart ─────────────────────────────────────────────
async def main():
    while True:
        bot = TimeTrackerBot()
        try:
            print(f"Starting bot at {now_cst().isoformat()}", flush=True)
            await bot.start(BOT_TOKEN)
        except Exception as e:
            print(f"Bot crashed: {e}. Restarting in 15s...", flush=True)
            try:
                await bot.close()
            except Exception:
                pass
            await asyncio.sleep(15)

if __name__ == "__main__":
    asyncio.run(main())
