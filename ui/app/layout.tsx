import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "FreshApply — Kể một lần, canh job mỗi ngày",
  description:
    "Onboarding bằng CV hoặc lời kể tự nhiên, radar tìm job Việt Nam, cơ hội remote an toàn và CV có bằng chứng.",
  icons: { icon: "/favicon.svg", shortcut: "/favicon.svg" },
  openGraph: {
    title: "FreshApply — From signal to a grounded application",
    description: "Radar săn job và cơ hội remote, CV có bằng chứng, assisted apply — Nam luôn tự duyệt và tự nộp.",
    images: [{ url: "/og.png", width: 1200, height: 630 }],
  },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="vi">
      <body>{children}</body>
    </html>
  );
}
