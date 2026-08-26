import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // 开发服务与 next build 使用不同目录，避免运行中构建覆盖 dev chunks，
  // 造成 HTML 仍为 200、CSS/JS 却因文件消失而返回 500。
  distDir: process.env.NODE_ENV === "development" ? ".next-dev" : ".next",
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  allowedDevOrigins: ["127.0.0.1"],
};

export default nextConfig;
