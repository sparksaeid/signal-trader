/**
 * `/dev/kit` -- every primitive, in every state, in both languages and themes.
 *
 * This is the first thing that goes through the tunnel to the phone, and it
 * exists so the visual language can be **rejected in five minutes**, before a
 * single screen has been built on top of it. Reviewing a design system through
 * the dashboard means arguing about the dashboard; reviewing it here means
 * arguing about the design system.
 *
 * It is also what Playwright snapshots, so "it still looks right" becomes a test
 * rather than a memory.
 *
 * **This page stays Persian, deliberately.** Every screen the owner uses is in
 * the catalogue and switches language; this one is not, and it is the only
 * exception in the app. Its text is not product copy -- it is sixty lines of
 * argument about why a control behaves the way it does, addressed to whoever is
 * reviewing the design system, in the language that review happens in. Putting
 * it in the shipped catalogue would double that catalogue to translate a page
 * no owner reaches, and would bury the copy that does need translating among
 * commentary that does not. `src/features/english.test.tsx` covers the five
 * screens and deliberately does not cover this one.
 */

import { useEffect, useState } from 'react'

import { Badge, Chip, Dot } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { HoldButton } from '@/components/ui/HoldButton'
import { Money, Num, Percent, Signed, SignedPercent } from '@/components/ui/Num'
import { Segment } from '@/components/ui/Segment'
import { Skeleton, SkeletonCard, SkeletonSwap } from '@/components/ui/Skeleton'
import { Card, Divider, Row, Screen, Section } from '@/components/ui/Surface'
import { Meter, TpLadder } from '@/components/ui/TpLadder'
import { haptic } from '@/design/haptics'
import { applyScheme, preferredScheme, type Scheme } from '@/shared/theme/applyTheme'

const SIDES = [
  { value: 'open', label: 'باز', badge: 3 },
  { value: 'pending', label: 'در انتظار', badge: 1 },
  { value: 'closed', label: 'بسته' },
] as const

export function KitScreen() {
  const [scheme, setScheme] = useState<Scheme>(preferredScheme)
  const [segment, setSegment] = useState<'open' | 'pending' | 'closed'>('open')
  const [loading, setLoading] = useState(true)
  const [pnl, setPnl] = useState(128.4)
  const [filled, setFilled] = useState(1)

  useEffect(() => applyScheme(scheme), [scheme])

  return (
    <Screen>
      <Section title="THEME">
        <Card className="p-3">
          <div className="flex gap-2">
            <Button
              variant={scheme === 'light' ? 'primary' : 'secondary'}
              size="sm"
              block
              onClick={() => setScheme('light')}
            >
              Light
            </Button>
            <Button
              variant={scheme === 'dark' ? 'primary' : 'secondary'}
              size="sm"
              block
              onClick={() => setScheme('dark')}
            >
              Dark
            </Button>
          </div>
        </Card>
      </Section>

      <Section title="NUMBERS — the app is mostly these">
        <Card className="p-4">
          <div className="mb-4 flex items-baseline justify-between">
            <span className="text-fg-dim text-xs">موجودی کل</span>
            <Money value={12480.5} className="text-2xl font-semibold" />
          </div>
          <div className="mb-4 flex items-baseline justify-between">
            <span className="text-fg-dim text-xs">سود امروز</span>
            <div className="flex items-baseline gap-2">
              <Signed value={pnl} className="text-lg font-semibold" />
              <SignedPercent value={(pnl / 12480.5) * 100} className="text-sm" />
            </div>
          </div>
          <Divider className="my-3" />
          <div className="grid grid-cols-3 gap-3 text-center">
            <div>
              <div className="text-fg-faint text-2xs">حجم</div>
              <Num value={0.0132} fraction={4} className="text-base" />
            </div>
            <div>
              <div className="text-fg-faint text-2xs">اهرم</div>
              <Num value={10} suffix="x" className="text-base" still />
            </div>
            <div>
              <div className="text-fg-faint text-2xs">نرخ برد</div>
              <Percent value={64.28} className="text-base" />
            </div>
          </div>
          <div className="mt-4 flex gap-2">
            <Button size="sm" block onClick={() => setPnl((v) => v + 37.2)}>
              سود
            </Button>
            <Button size="sm" block onClick={() => setPnl((v) => v - 91.6)}>
              زیان
            </Button>
          </div>
          <p className="text-fg-faint mt-3 text-2xs leading-relaxed">
            ارقام لاتین می‌مانند و آینه نمی‌شوند — قیمت نثر نیست. تغییر رقم‌به‌رقم است، و رنگ علامت
            از میان خنثی رد می‌شود نه با پرش.
          </p>
        </Card>
      </Section>

      <Section title="POSITION — the densest control here">
        <Card className="p-4">
          <div className="mb-3 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="font-medium">BTC/USDT</span>
              <Badge tone="long">خرید / Long</Badge>
            </div>
            <Signed value={41.2} className="text-base font-semibold" />
          </div>
          <TpLadder total={3} done={filled} remaining={1 - filled / 3} trailed={filled > 0} />
          <div className="mt-4 flex gap-2">
            <Button size="sm" block onClick={() => setFilled((v) => (v + 1) % 4)}>
              هدف بعدی
            </Button>
          </div>
          <p className="text-fg-faint mt-3 text-2xs leading-relaxed">
            پله‌ی پرشده با یک overshoot کوچک می‌نشیند و تیکش می‌ماند. نشانگر سمت چپ حد ضرر است:
            خاکستری یعنی سر جایش، سبز یعنی جابه‌جا شده، قرمز یعنی صرافی تأییدش نکرده.
          </p>
        </Card>

        <Card className="mt-3 p-4">
          <TpLadder total={4} done={0} protected={false} />
          <p className="text-short mt-2 text-2xs">بدون حفاظت — بلندترین چیز روی کارت</p>
        </Card>
      </Section>

      <Section title="EXPOSURE">
        <Card className="p-4">
          <Meter value={640} max={1000} label="ارزش کل پوزیشن‌ها" />
          <div className="h-3" />
          <Meter value={910} max={1000} label="نزدیک سقف" />
        </Card>
      </Section>

      <Section title="SEGMENT">
        <Segment options={SIDES} value={segment} onChange={setSegment} />
      </Section>

      <Section title="BUTTONS">
        <Card className="space-y-3 p-4">
          <div className="flex flex-wrap gap-2">
            <Button variant="primary">اصلی</Button>
            <Button variant="secondary">ثانویه</Button>
            <Button variant="ghost">شبح</Button>
            <Button variant="destructive">بستن</Button>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm">کوچک</Button>
            <Button size="md">متوسط</Button>
            <Button size="lg">بزرگ</Button>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button disabled>غیرفعال</Button>
            <Button loading>در حال ارسال</Button>
          </div>
          <p className="text-fg-faint text-2xs leading-relaxed">
            فشردن آنی است و فقط رها شدن فنر می‌خورد. دکمه‌ی غیرفعال شکل و برچسبش را نگه می‌دارد و
            فقط کنتراست می‌بازد.
          </p>
        </Card>
      </Section>

      <Section title="HOLD TO CONFIRM">
        <Card className="p-6">
          <div className="flex items-center justify-around">
            <HoldButton label="توقف اضطراری" danger onComplete={() => haptic.confirm()}>
              <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor">
                <rect x="6" y="6" width="12" height="12" rx="2" strokeWidth="2" />
              </svg>
            </HoldButton>
            <HoldButton label="بستن کامل" onComplete={() => haptic.confirm()}>
              <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor">
                <path d="M6 6l12 12M18 6L6 18" strokeWidth="2" strokeLinecap="round" />
              </svg>
            </HoldButton>
          </div>
          <p className="text-fg-faint mt-4 text-2xs leading-relaxed">
            نه تپ، که تصادفی زده می‌شود؛ نه دیالوگ، که لحظه‌ی نیازش کسی حوصله‌ی خواندن ندارد. رها
            کردن زودهنگام حلقه را از همان‌جا برمی‌گرداند.
          </p>
        </Card>
      </Section>

      <Section title="STATUS">
        <Card className="p-4">
          <div className="mb-3 flex flex-wrap gap-2">
            <Badge tone="accent">دمو</Badge>
            <Badge tone="neutral">کاغذی</Badge>
            <Badge tone="warn">نیمه‌سالم</Badge>
            <Badge tone="short">خراب</Badge>
          </div>
          <div className="flex flex-wrap gap-4">
            <Dot tone="long" label="سالم" />
            <Dot tone="warn" label="نیمه‌سالم" />
            <Dot tone="short" label="قطع" />
            <Dot tone="neutral" label="نامشخص" />
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            <Chip selected>همه</Chip>
            <Chip>معامله‌شده</Chip>
            <Chip>رد شده</Chip>
          </div>
        </Card>
      </Section>

      <Section title="ROWS">
        <Card>
          <Row label="زبان" value="فارسی" onClick={() => haptic.press()} />
          <Row label="منطقه‌ی زمانی" value="Asia/Tehran" />
          <Row label="حالت پوزیشن" value="دوطرفه (هج)" hint="در فرم اکانت قابل تغییر است" />
          <Row label="کلید API" value="43044e18…" hint="هرگز برگردانده نمی‌شود" />
        </Card>
      </Section>

      <Section title="LOADING — no spinner, anywhere">
        <SkeletonSwap id="kit-demo" loading={loading} skeleton={<SkeletonCard lines={2} />}>
          <Card className="p-4">
            <div className="mb-2 font-medium">داده رسید</div>
            <p className="text-fg-dim text-sm">
              اسکلتون دقیقاً همان ارتفاع را رزرو کرده بود، پس هیچ‌چیز جابه‌جا نشد.
            </p>
          </Card>
        </SkeletonSwap>
        <div className="mt-3">
          <Button size="sm" block onClick={() => setLoading((v) => !v)}>
            {loading ? 'بارگذاری تمام' : 'دوباره'}
          </Button>
        </div>
        <div className="mt-4 space-y-2">
          <Skeleton height={14} width="70%" />
          <Skeleton height={14} width="45%" />
        </div>
      </Section>

      <Section title="TYPE SCALE">
        <Card className="space-y-2 p-4">
          <div className="text-2xl font-semibold">۴۰ — قهرمان سرمایه</div>
          <div className="text-xl font-semibold">۲۸ — عدد بزرگ</div>
          <div className="text-lg">۲۰ — عنوان</div>
          <div className="text-md">۱۷ — عنوان کوچک</div>
          <div className="text-base">۱۵ — متن اصلی، که بیشتر اپ همین است</div>
          <div className="text-sm text-fg-dim">۱۳ — متن فرعی</div>
          <div className="text-xs text-fg-dim">۱۲ — برچسب</div>
          <div className="text-2xs text-fg-faint">۱۱ — ریزنویس</div>
        </Card>
      </Section>
    </Screen>
  )
}
