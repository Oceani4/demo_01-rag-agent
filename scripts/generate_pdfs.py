"""Generate synthetic Cyrillic PDF knowledge base documents for NordFlow."""

from __future__ import annotations

from pathlib import Path

from fpdf import FPDF

ROOT_DIR = Path(__file__).resolve().parent.parent
KB_DIR = ROOT_DIR / "data" / "kb"

FONT_CANDIDATES = [
    Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/TTF/LiberationSans-Regular.ttf"),
    Path("/usr/share/fonts/noto/NotoSans-Regular.ttf"),
]

BOLD_FONT_CANDIDATES = [
    Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/TTF/LiberationSans-Bold.ttf"),
    Path("/usr/share/fonts/noto/NotoSans-Bold.ttf"),
]


def _pick_font(candidates: list[Path], fallback: Path | None = None) -> Path:
    for path in candidates:
        if path.exists():
            return path
    if fallback is not None:
        return fallback
    raise FileNotFoundError(f"No Cyrillic TTF font found among: {candidates}")


class NordFlowPDF(FPDF):
    def __init__(self, doc_title: str) -> None:
        super().__init__()
        self.doc_title = doc_title
        regular = _pick_font(FONT_CANDIDATES)
        bold = _pick_font(BOLD_FONT_CANDIDATES, fallback=regular)
        self.add_font("DejaVu", "", str(regular))
        self.add_font("DejaVu", "B", str(bold))
        self.set_auto_page_break(auto=True, margin=18)

    def header(self) -> None:
        self.set_font("DejaVu", "B", 9)
        self.set_text_color(100, 110, 125)
        self.cell(0, 8, f"NordFlow · {self.doc_title}", align="L")
        self.ln(10)
        self.set_text_color(20, 24, 32)

    def footer(self) -> None:
        self.set_y(-13)
        self.set_font("DejaVu", "", 8)
        self.set_text_color(120, 130, 145)
        self.cell(0, 8, f"Страница {self.page_no()}", align="C")

    def heading(self, text: str) -> None:
        self.set_font("DejaVu", "B", 13)
        self.ln(2)
        self.multi_cell(0, 7, text)
        self.ln(2)

    def paragraph(self, text: str) -> None:
        self.set_font("DejaVu", "", 10.5)
        self.multi_cell(0, 6, text)
        self.ln(3)


def generate_refund_policy(output_path: Path) -> None:
    pdf = NordFlowPDF("Регламент возвратов v2.3")

    # Page 1
    pdf.add_page()
    pdf.heading("Политика возвратов средств NordFlow")
    pdf.heading("1. Общие положения")
    pdf.paragraph(
        "Настоящий регламент определяет порядок рассмотрения и согласования возвратов "
        "для клиентов облачной платформы NordFlow. Все возвраты выполняются строго через "
        "подтверждение ответственного сотрудника (Human-in-the-Loop). AI-ассистент не имеет "
        "права проводить финансовые списания или возвраты автоматически без нажатия Approve."
    )
    pdf.paragraph(
        "Оператор поддержки обязан проверить данные заказа по коду (например, ORD-1042), "
        "возраст покупки в днях, категорию услуги, статус платежа и наличие подтверждённых "
        "инцидентов уровня SEV-1 до формирования заявки на возврат."
    )

    # Page 2
    pdf.add_page()
    pdf.heading("2. Стандартные условия и пороги согласования")
    pdf.paragraph(
        "2.1. Стандартный возврат уровня L1: заказ категории subscription оплачен не более "
        "14 календарных дней назад, статус платежа paid, и сумма возврата не превышает "
        "5 000 ₽. Заявка создаётся в очереди HITL с уровнем подтверждения L1 (оператор поддержки)."
    )
    pdf.paragraph(
        "2.2. Расширенный возврат уровня L2: если сумма возврата превышает 5 000 ₽ (включая "
        "тарифы Business 18 900 ₽ и Enterprise 59 000 ₽) при соблюдении срока 14 дней, "
        "требуется подтверждение руководителя поддержки уровня L2."
    )
    pdf.heading("3. Исключение по SLA (инцидент SEV-1)")
    pdf.paragraph(
        "3.1. При подтверждённом критическом инциденте SEV-1 длительностью более 4 часов "
        "клиентам тарифов Business и Enterprise предоставляется право на компенсацию 20% "
        "или полный возврат за расчётный период независимо от стандартного лимита 5 000 ₽. "
        "Оформление такого возврата выполняется строго через уровень согласования L2."
    )

    # Page 3
    pdf.add_page()
    pdf.heading("4. Невозвратные случаи и ограничения")
    pdf.paragraph(
        "4.1. Истечение срока: по заказам старше 14 календарных дней без подтверждённого "
        "инцидента SEV-1 автоматическое одобрение возврата запрещено. Оператор может "
        "создать эскалацию в команду billing для индивидуального рассмотрения."
    )
    pdf.paragraph(
        "4.2. Кастомная интеграция (custom_integration): разовые услуги разработки "
        "коннекторов, миграции под ключ и индивидуальной интеграции являются невозвратными "
        "после начала работ. Запросы на возврат по категории custom_integration отклоняются "
        "со ссылкой на §4.2 настоящего регламента."
    )
    pdf.paragraph(
        "4.3. Спорные платежи (disputed): заказы в статусе disputed передаются в команду "
        "antifraud с приоритетом high или critical. Проведение возврата по таким заказам "
        "через первую линию поддержки строго запрещено."
    )
    pdf.output(str(output_path))


def generate_onboarding_pdf(output_path: Path) -> None:
    pdf = NordFlowPDF("Онбординг и миграция данных")

    pdf.add_page()
    pdf.heading("Руководство по онбордингу и миграции в NordFlow")
    pdf.heading("1. Варианты импорта данных")
    pdf.paragraph(
        "Новые клиенты могут импортировать историю заказов и контактов тремя способами: "
        "загрузка файлов CSV (кодировка UTF-8, до 100 000 строк за одну операцию), "
        "коннектор из amoCRM по OAuth2 и пакетный импорт из Битрикс24 через входящий вебхук."
    )
    pdf.paragraph(
        "На тарифе Starter доступен только самостоятельный импорт CSV. Автоматические "
        "коннекторы и помощь инженера по миграции включены в тарифы Business и Enterprise."
    )

    pdf.add_page()
    pdf.heading("2. Сроки и этапы миграции")
    pdf.paragraph(
        "2.1. Типовая миграция базы до 50 000 заказов из amoCRM или Битрикс24 занимает "
        "от 2 до 5 рабочих дней с момента получения тестовой выгрузки и схемы полей."
    )
    pdf.paragraph(
        "2.2. Перед финальным переключением выполняется тестовый прогон на staging-аккаунте, "
        "сверка контрольных сумм и валидация дубликатов по внешнему идентификатору заказа."
    )
    pdf.paragraph(
        "2.3. Индивидуальные коннекторы к внутренним ERP-системам оформляются как услуга "
        "custom_integration. Оплата таких работ не подлежит возврату согласно политике "
        "возвратов (§4.2 документа 03_refund_policy.pdf)."
    )
    pdf.output(str(output_path))


def main() -> None:
    KB_DIR.mkdir(parents=True, exist_ok=True)
    generate_refund_policy(KB_DIR / "03_refund_policy.pdf")
    generate_onboarding_pdf(KB_DIR / "07_onboarding_and_migrations.pdf")
    print(f"Generated PDFs in {KB_DIR}")


if __name__ == "__main__":
    main()
