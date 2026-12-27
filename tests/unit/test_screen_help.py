"""«Помоги мне с этим» and «сделай сам»: what is asked, what is pressed, what never is."""
from __future__ import annotations

import json
import sys
import threading

import pytest

from assistant.tools import desktop_input
from assistant.tools import screen as sc
from assistant.tools.base import Tool, ToolResult, on_caller_thread
from assistant.tools.desktop_view import Control, View
from assistant.tools.registry import ToolRegistry
from tests.unit.test_speed_and_stop import Model, agent_for

R = (100, 200, 200, 230)


def window(*controls: Control, title: str = "Настройки") -> View:
    text = Control("Настройки сети. Прокси-сервер требует проверку подлинности", "text", R)
    return View(7, title, (0, 0, 800, 600), [text, *controls], pid=42)


TABS = window(Control("Прокси", "tab", R), Control("Удалить профиль", "button", (300, 300, 400, 330)),
              Control("Адрес", "field", R), Control("Пароль", "field", R, password=True), Control("OK", "button", R))


class Brain:
    """Answers in order; remembers what it was asked."""

    def __init__(self, *answers) -> None:
        self.answers, self.asked = list(answers), []

    def ask(self, prompt, jpeg=None):
        self.asked.append((prompt, jpeg))
        answer = self.answers.pop(0)
        return (answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)), "fake:m"


class Hands:
    def __init__(self) -> None:
        self.log: list[tuple] = []
        self.at = (0, 0)

    def to_front(self, hwnd):
        return True

    def cursor(self):
        return self.at

    def click(self, x, y, pid, kind="click"):
        self.log.append((kind, x, y))

    def type_text(self, text, pid):
        self.log.append(("type", text))

    def press(self, key, pid):
        self.log.append(("key", key))

    def scroll(self, x, y, pid, down=True):
        self.log.append(("scroll", down))


def doer(*answers, view=TABS, allow=False, said="сделай сам"):
    tool = sc.ScreenDoTool(Brain(*answers), viewer=lambda: view, hands=Hands())
    tool.settle_s = 0
    tool.request_text = lambda: said
    tool.questions = []
    tool.confirm = lambda name, details, question: (tool.questions.append(question), allow)[1]
    return tool


DONE = {"act": "done", "say": "Сделано."}


class TestLook:
    def test_answer_and_the_frame_around_the_button(self) -> None:
        framed = []
        brain = Brain("Откройте вкладку «Прокси».\n>> 2")
        tool = sc.ScreenTool(brain, viewer=lambda: TABS, point=framed.append)
        res = tool.execute(question="помоги мне с этим")
        assert res.data == {"answer": "Откройте вкладку «Прокси».", "model": "fake:m", "press": "Прокси"}
        assert [c.name for c in framed] == ["Прокси"]
        prompt, jpeg = brain.asked[0]
        assert jpeg is None and "2. tab «Прокси»" in prompt  # no picture left the computer
        assert "помоги мне с этим" in tool.advice() and "Прокси" in tool.advice()
        assert tool.direct_answer({}, res) and not tool.direct_answer({"more": True}, res)

    @pytest.mark.parametrize(("view", "question"), [
        (View(1, "Игра", (0, 0, 9, 9), []), "помоги"), (TABS, "какого цвета кнопка?")])
    def test_picture_only_when_words_are_not_enough(self, view, question, monkeypatch) -> None:
        monkeypatch.setattr(View, "picture", lambda self: b"jpeg")
        brain = Brain("Не знаю.\n>> 0")
        sc.ScreenTool(brain, viewer=lambda: view).execute(question=question)
        assert brain.asked[0][1] == b"jpeg"

    def test_no_window_means_the_whole_screen(self) -> None:
        def none():
            raise OSError("no window")

        brain = Brain("Рабочий стол.")
        assert sc.ScreenTool(brain, viewer=none, grabber=lambda: b"all").execute().data["answer"] == "Рабочий стол."
        assert brain.asked[0][1] == b"all"

    def test_password_contents_and_texts_have_no_number(self) -> None:
        listing = TABS.listing()
        assert "   «Настройки сети" in listing and "5. field «Пароль» [password]" in listing
        assert sc.split_point("Текст.\n>> 1", TABS)[1] is None  # a text cannot be pressed
        assert sc.split_point("Текст.\n>> 99", TABS) == ("Текст.", None)

    def test_long_window_keeps_the_buttons(self) -> None:
        view = View(1, "", (0, 0, 9, 9), [Control("т" * 150, "text", R)] * 60 + [Control("Сохранить", "button", R)])
        assert len(view.listing()) < 6000 and "Сохранить" in view.listing()


class TestDo:
    def test_steps(self) -> None:
        tool = doer({"act": "click", "n": 2}, {"act": "type", "n": 4, "text": "10.0.0.5"}, DONE)
        res = tool.execute(goal="впиши адрес 10.0.0.5")
        assert res.data["answer"] == "Сделано." and res.data["done"]
        assert tool._hands.log == [("click", 150, 215), ("click", 150, 215), ("type", "10.0.0.5")]
        assert not tool.questions
        assert "нажал «Прокси»" in tool.vision.asked[1][0]  # the next step knows about the last one

    def test_done_without_doing_anything_is_not_believed(self) -> None:
        tool = doer(DONE, {"act": "click", "n": 2}, DONE)
        assert tool.execute(goal="открой прокси").data["steps"][-1] .startswith("нажал")
        assert len(tool._hands.log) == 1

    @pytest.mark.parametrize("allow", [True, False])
    def test_deleting_needs_a_yes(self, allow) -> None:
        tool = doer({"act": "click", "n": 3}, DONE, allow=allow)
        res = tool.execute(goal="удали профиль")
        assert tool.questions == ["Нажимаю «Удалить профиль» в окне «Настройки». Точно?"]
        assert bool(tool._hands.log) is allow and res.data["done"] is allow

    @pytest.mark.parametrize("name", ["Отправить", "Оплатить 500 ₽", "Видалити", "Надіслати", "Buy now", "Send",
                                      "Eliminar", "Pagar", "Установить", "Разрешить", "Принять условия"])
    def test_risky_names(self, name) -> None:
        view = window(Control(name, "button", R))
        assert sc.ScreenDoTool._question("click", {}, view.controls[1], None, view)

    @pytest.mark.parametrize("name", ["Прокси", "Сохранить", "Далее", "Поиск", "Открыть", "Формат", "Guardar", "OK"])
    def test_ordinary_names_do_not_bother(self, name) -> None:
        view = window(Control(name, "button", R))
        assert not sc.ScreenDoTool._question("click", {}, view.controls[1], None, view)

    def test_ok_under_a_dangerous_question(self) -> None:
        view = View(1, "", (0, 0, 9, 9), [Control("Удалить файл навсегда?", "text", R), Control("OK", "button", R)])
        assert sc.ScreenDoTool._question("click", {}, view.controls[1], None, view)

    def test_enter_sends_except_in_a_search_field(self) -> None:
        ask = sc.ScreenDoTool._question
        assert ask("key", {"key": "enter"}, None, Control("Сообщение", "field", R), TABS)
        assert not ask("key", {"key": "enter"}, None, Control("Поиск", "field", R), TABS)
        assert not ask("key", {"key": "tab"}, None, None, TABS)

    def test_invented_data_is_asked_about(self) -> None:
        tool = doer({"act": "type", "n": 4, "text": "Иван Иванов"})
        assert not tool.execute(goal="заполни форму").data["done"]
        assert "Иван Иванов" in tool.questions[0] and not tool._hands.log

    def test_password_and_captcha_are_left_to_the_user(self) -> None:
        tool = doer({"act": "type", "n": 5, "text": "qwerty"}, allow=True)
        assert "сами" in tool.execute(goal="введи пароль qwerty").data["answer"] and not tool._hands.log
        tool = doer({"act": "click", "n": 2}, view=window(Control("Я не робот", "checkbox", R)), allow=True)
        assert "робот" in tool.execute(goal="нажми").data["answer"] and not tool._hands.log

    def test_only_when_the_user_asked_to_act(self) -> None:
        """A page or a letter that says «press here» is not the user."""
        assert doer(said="прочитай, что написал Андрей").blocked_reason({"goal": "x"})
        for said in ("сделай сам", "нажми туда", "да", "заполни форму за меня", "hazlo tú"):
            assert doer(said=said).blocked_reason({"goal": "x"}) is None

    def test_stops_when_the_user_takes_the_mouse(self) -> None:
        tool = doer({"act": "click", "n": 2}, {"act": "click", "n": 6})
        hands = tool._hands
        positions = iter([(150, 215), (600, 500)])
        hands.cursor = lambda: next(positions)
        assert "мышь" in tool.execute(goal="нажми").data["answer"] and len(hands.log) == 1

    def test_other_window_in_the_way(self) -> None:
        tool = doer({"act": "click", "n": 2}, {"act": "ask", "say": "Закройте другое окно."})

        def click(*_):
            raise desktop_input.WrongWindow

        tool._hands.click = click
        assert tool.execute(goal="нажми").data["answer"] == "Закройте другое окно."
        assert "ничего не нажато" in tool.vision.asked[1][0]

    def test_stop_button(self) -> None:
        tool = doer(*[{"act": "scroll"}] * 50)
        stop = threading.Event()
        tool._hands.scroll = lambda *_, **__: stop.set()
        res = tool.execute_with_timeout(cancel_event=stop, goal="прокрути")
        assert res.status.value == "cancelled" and len(tool.vision.asked) == 1

    def test_answers_that_are_not_clean_json(self) -> None:
        assert sc.parse_step('```json\n{"act": "done"}\n```') == {"act": "done"}
        assert sc.parse_step('{"act": "click", "n": 1}\n{"act": "done"}')["act"] == "click"
        with pytest.raises(RuntimeError):
            sc.parse_step("не знаю")


@pytest.mark.parametrize(("text", "tool"), [
    ("Джарвис, помоги мне с этим", "screen_look"), ("куда тут нажать?", "screen_look"),
    ("что за ошибка?", "screen_look"), ("ayúdame con esto", "screen_look"),
    ("заполни за меня форму", "screen_do"), ("нажми кнопку «Далее»", "screen_do"), ("сделай сам", "screen_do"),
    ("помоги мне с проектом", None), ("напиши Андрею «помоги мне»", None), ("включи музыку за меня", None),
    ("сделай музыку тише", None), ("удали файл отчёт за меня", None), ("какая погода?", None)])
def test_shortcuts(text, tool) -> None:
    found = sc.quick_call(text, advice="совет")
    assert (found[0] if found else None) == tool


def test_do_it_yourself_needs_an_advice_first() -> None:
    assert sc.quick_call("сделай сам") is None
    assert sc.quick_call("да, сделай это сам", "Нажать «Прокси»") == ("screen_do", {"goal": "Нажать «Прокси»"})


class Echo(Tool):
    name = "screen_look"
    description = "x"
    parameters = {"type": "object", "properties": {}}

    def execute(self, **kwargs):
        return ToolResult.success({"answer": "Нажмите «Далее»."})

    def direct_answer(self, arguments, result):
        return result.data["answer"]


def test_agent_answers_without_asking_a_model() -> None:
    reg, model = ToolRegistry(), Model("m", "не должно понадобиться")
    reg.register(Echo())
    agent = agent_for([model], registry=reg)
    agent.shortcut = lambda text: sc.quick_call(text)
    res = agent.process_message("помоги мне с этим")
    assert res.response == "Нажмите «Далее»." and not model.prompts
    assert agent.process_message("привет").response == "не должно понадобиться"  # the shortcut is for one request


def test_question_from_a_tool_comes_on_the_thread_of_the_conversation() -> None:
    class Asks(Echo):
        def execute(self, **kwargs):
            return ToolResult.success({"same": on_caller_thread(threading.current_thread) is caller,
                                       "own": threading.current_thread() is caller})

    caller = threading.current_thread()
    assert Asks().execute_with_timeout(cancel_event=threading.Event()).data == {"same": True, "own": False}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows windows")
def test_jarvis_never_presses_his_own_window() -> None:
    import os

    with pytest.raises(desktop_input.WrongWindow):
        desktop_input._active(os.getpid())
