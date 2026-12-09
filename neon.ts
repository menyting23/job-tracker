import { defineConfig } from "@neon/config/v1";

export default defineConfig({
  auth: false,
  functions: {
    // Telegram webhook for instant bot commands. Deploy: `neon deploy --env .env`
    tgbot: {
      name: "telegram bot webhook",
      source: "bot/index.ts",
      env: {
        TELEGRAM_BOT_TOKEN: { value: process.env.TELEGRAM_BOT_TOKEN, required: true },
        TELEGRAM_CHAT_ID: { value: process.env.TELEGRAM_CHAT_ID, required: true },
        TELEGRAM_WEBHOOK_SECRET: { value: process.env.TELEGRAM_WEBHOOK_SECRET, required: true },
      },
    },
  },
  // Branch policy: per-branch tuning
  branch: (branch) => {
    if (branch.isDefault) {
      return {};
    }
    if (!branch.exists) {
      // New non-default branches: auto-expire
      return { ttl: "7d" };
    }
    return {};
  },
});
