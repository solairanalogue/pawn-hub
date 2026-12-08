#!/usr/bin/env python3
"""Pawn Hub: a chess move helper for macOS.

Finds the chess board on your screen by itself, follows the game, and
draws the best moves as arrows right on the board. Option+Space hides or
shows the advice.
"""
import math
import os
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox

import chess
import numpy as np
from PIL import Image

import macos
from boardfind import find_board
from coach import Coach, classify, cp, fmt, review_text
from explain import explain
from openings import name_for
from tracker import GameTracker
from vision import CalibrationError, Recognizer, START_FEN

APP_DIR = os.path.expanduser("~/.chess_helper")
CALIB_PATH = os.path.join(APP_DIR, "calibration.npz")
OVERLAY_TITLE = "chess-helper-overlay"
POLL = 0.25            # seconds between looks at the board
SEARCH_EVERY = 2.5     # seconds between whole-screen searches for the board
LOST_FRAMES = 8        # unreadable looks in a row before searching again
FIT_LIMIT = 40.0       # how far squares may differ from the learned pieces
POST_EVERY = 0.5       # seconds between live analysis updates

FONT, MONO = "Avenir Next", "Menlo"
BG, CARD, CARD2, LINE = "#0e1116", "#171b22", "#222833", "#2e3542"
INK, MUTED = "#f4f6fa", "#8a93a5"
GREEN, BLUE, AMBER, RED = "#35d07f", "#4aa3ff", "#ffb547", "#ff5f56"
LIGHT, DARK = "#e6e9ef", "#7f8ca6"          # mini board squares
ARROWS = [GREEN, BLUE, AMBER]
GLYPH = {"k": "\u265a", "q": "\u265b", "r": "\u265c", "b": "\u265d", "n": "\u265e", "p": "\u265f"}
OUTLINE = {"k": "\u2654", "q": "\u2655", "r": "\u2656", "b": "\u2657", "n": "\u2658", "p": "\u2659"}
RATING_COLOURS = {"Best": GREEN, "Good": "#9be3b4", "Inaccuracy": "#ffd166",
                  "Mistake": AMBER, "Blunder": RED}


def win_pct(score):
    """Win % for the side a score belongs to (Lichess's formula for human games)."""
    if score.is_mate():
        return 100 if score.mate() > 0 else 0
    return round(50 + 50 * (2 / (1 + math.exp(-0.00368208 * score.score())) - 1))


class Worker(threading.Thread):
    """Watches the screen, follows the game, and runs Stockfish."""

    def __init__(self, out):
        super().__init__(daemon=True)
        self.out = out
        self.running = True
        self.paused = False
        self.max_think = 10.0
        self.cap = macos.ScreenCapture()
        self.mask = None                 # our own window (x, y, w, h), ignored when searching
        self.region = None               # board (x0, y0, x1, y1) in screen points
        self.lost = True
        self.rec = None
        self.calibrate_request = False
        self.reset_request = False
        self.coach = None
        self.tracker = GameTracker()
        self.white_bottom = True
        self.review, self.timeline = [], []
        self.last_advice = None
        self.analysis = None
        self.threat = (None, None)
        self.base = {}
        self.last_search = 0.0
        self.said_permission = False

    def post(self, **kw):
        self.out.put(kw)

    # ---- main loop -----------------------------------------------------
    def run(self):
        try:
            self.coach = Coach()
        except Exception as e:  # noqa: BLE001
            self.post(error=str(e))
            return
        if os.path.exists(CALIB_PATH):
            try:
                self.rec, self.region = Recognizer.load(CALIB_PATH)
                self.white_bottom = self.rec.white_bottom
                self.lost = False
                self.post(region=self.region)
            except Exception:  # noqa: BLE001
                self.rec = None
        self.post(status="Looking for a chess board…")
        last_grid, done_grid, bad = None, None, 0
        while self.running:
            time.sleep(POLL)
            try:
                if self.paused:
                    self.stop_analysis()
                    continue
                if self.lost or not self.region:
                    if self.search():
                        last_grid = done_grid = None
                    continue
                img = self.grab_region()
                if self.calibrate_request:
                    self.calibrate_request = False
                    self.learn(img, loud=True)
                    last_grid = done_grid = None
                    continue
                if not self.rec:
                    self.learn(img, loud=False)
                    continue
                if self.reset_request:
                    self.reset_request = False
                    self.tracker = GameTracker()
                    done_grid = None
                grid = self.rec.read_grid(img)
                if not self.readable(grid):
                    bad += 1
                    if bad >= LOST_FRAMES:
                        self.lost = True
                        self.stop_analysis()
                        self.post(status="Lost the board. Looking for it…")
                    continue
                bad = 0
                if grid != last_grid:            # wait for the picture to settle
                    last_grid = grid
                    continue
                if grid != done_grid or self.tracker.pending is not None:
                    self.handle(grid)
                    done_grid = grid
                self.pump_analysis()
            except PermissionError as e:
                if not self.said_permission:
                    self.said_permission = True
                    self.post(error=str(e))
                time.sleep(3)
            except Exception as e:  # noqa: BLE001  keep watching whatever happens
                self.post(status=f"Hiccup: {e}")
                time.sleep(1)

    def readable(self, grid):
        flat = [p for row in grid for p in row]
        return flat.count("K") == 1 and flat.count("k") == 1 and self.rec.last_fit < FIT_LIMIT

    def grab_region(self):
        x0, y0, x1, y1 = self.region
        return Image.fromarray(np.ascontiguousarray(self.cap.grab(x0, y0, x1 - x0, y1 - y0)))

    # ---- finding the board and learning the pieces ----------------------
    def search(self):
        now = time.time()
        if now - self.last_search < SEARCH_EVERY:
            return False
        self.last_search = now
        sx, sy, sw, sh = self.cap.screen_rect()
        img = np.array(self.cap.grab(sx, sy, sw, sh))
        scale = img.shape[1] / sw
        if self.mask:
            mx, my, mw, mh = (int(round(v * scale)) for v in
                              (self.mask[0] - sx, self.mask[1] - sy, self.mask[2], self.mask[3]))
            img[max(0, my):max(0, my + mh), max(0, mx):max(0, mx + mw)] = 0
        found = find_board(img)
        if not found:
            self.post(status="Looking for a chess board… (open a game on chess.com)")
            return False
        x, y, side = found
        crop = Image.fromarray(np.ascontiguousarray(img[y:y + side, x:x + side]))
        region = (int(round(sx + x / scale)), int(round(sy + y / scale)),
                  int(round(sx + (x + side) / scale)), int(round(sy + (y + side) / scale)))
        if self.rec and self.readable(self.rec.read_grid(crop)):
            self.adopt(region)
            self.post(status="Found the board.")
            return True
        self.region = region
        if self.learn(crop, loud=False):
            return True
        return False

    def adopt(self, region):
        self.region = region
        self.lost = False
        if self.rec:
            os.makedirs(APP_DIR, exist_ok=True)
            self.rec.save(CALIB_PATH, region)
        self.post(region=region)

    def learn(self, img, loud):
        try:
            rec = Recognizer.calibrate(img)
        except CalibrationError as e:
            if loud:
                self.post(error=str(e))
            else:
                self.post(status="Found a board. Start a new game (don't move yet) "
                                 "so I can learn your pieces.")
            return False
        self.rec = rec
        self.white_bottom = rec.white_bottom
        self.tracker = GameTracker()
        self.adopt(self.region)
        side = "White" if self.white_bottom else "Black"
        self.post(status=f"Learned your pieces. You're playing {side}.")
        return True

    # ---- following the game --------------------------------------------
    def handle(self, grid):
        fen = Recognizer.grid_to_fen(grid, self.white_bottom)
        if fen != START_FEN and Recognizer.grid_to_fen(grid, not self.white_bottom) == START_FEN:
            self.white_bottom = not self.white_bottom     # new game with the other colour
            fen = START_FEN
        me = chess.WHITE if self.white_bottom else chess.BLACK
        ev = self.tracker.update(fen, me, time.time())
        if ev in ("same", "wait"):
            return
        if ev == "invalid":
            self.post(status="Can't make sense of the board. Is something covering it?")
            return
        self.stop_analysis()
        if ev == "new_game":
            self.review, self.timeline, self.last_advice = [], [], None
        board = self.tracker.board
        self.base = {"fen": board.fen(), "white_bottom": self.white_bottom, "my_color": me,
                     "last_move": board.peek() if board.move_stack else None,
                     "opening": name_for(self.tracker.san_history())}
        rating = self.score_pushed_moves(me) if ev == "move" else None

        if board.is_game_over():
            o = board.outcome()
            msg = "Draw." if o.winner is None else ("You won!" if o.winner == me else "The bot won.")
            self.add_point(board.fen(), self.label_last(board),
                           50 if o.winner is None else (100 if o.winner == me else 0))
            self.post(**self.base, status=f"Game over. {msg}", moves=[], threat=None, rating=rating,
                      eval_score=None, wdl=None, review=review_text(self.review),
                      timeline=list(self.timeline))
            return

        score = self.coach.evaluate(board, 0.3, me)
        self.add_point(board.fen(), self.label_last(board), win_pct(score))
        if board.turn != me:
            self.post(**self.base, status="Bot's turn…", moves=[], threat=None, rating=rating,
                      eval_score=(cp(score), fmt(score)), wdl=self.coach.last_wdl)
            return
        text, move = self.coach.threat(board, 0.4, score)
        self.threat = (text, move)
        self.an_board = board.copy()
        self.an_started = time.time()
        self.last_post = 0.0
        self.last_sig = None
        self.analysis = self.coach.start(self.an_board)
        self.post(**self.base, status="Thinking…", moves=[], rating=rating, threat=text,
                  threat_move=(move.from_square, move.to_square) if move else None,
                  eval_score=(cp(score), fmt(score)), wdl=self.coach.last_wdl)

    def score_pushed_moves(self, me):
        """Rate your move that just appeared, and put every new move on the graph."""
        pushed = self.tracker.last_pushed
        b = self.tracker.board.copy()
        for _ in pushed:
            b.pop()
        rating = None
        for turn, san, move in pushed:
            label = f"{b.fullmove_number}{'.' if turn == chess.WHITE else '...'} {san}"
            b.push(move)
            if turn == me and self.last_advice:
                rating = self.rate(b, me, san, move, label)
            elif b.fen() != self.tracker.board.fen():
                self.add_point(b.fen(), label, win_pct(self.coach.evaluate(b, 0.2, me)))
        self.last_advice = None
        return rating

    def rate(self, b_after, me, san, move, label):
        _, best_score, best_san, best_move = self.last_advice
        after = self.coach.evaluate(b_after, 0.5, me)
        loss = max(0, cp(best_score) - cp(after))
        verdict = classify(loss, move == best_move)
        note = verdict if verdict == "Best" else f"{verdict} (best was {best_san})"
        self.review.append({"move_no": (len(b_after.move_stack) + 1) // 2, "san": san,
                            "best": best_san, "loss": loss, "label": verdict})
        self.add_point(b_after.fen(), label, win_pct(after), mark=verdict, note=note)
        return verdict, f"{san}: {note}"

    @staticmethod
    def label_last(board):
        if not board.move_stack:
            return "Start"
        b = board.copy()
        m = b.pop()
        return f"{b.fullmove_number}{'.' if b.turn == chess.WHITE else '...'} {b.san(m)}"

    def add_point(self, fen, label, win, mark=None, note=None):
        if self.timeline and self.timeline[-1]["fen"] == fen:
            self.timeline[-1]["win"] = win
            if mark:
                self.timeline[-1].update(mark=mark, note=note)
            return
        self.timeline.append({"fen": fen, "label": label, "win": win, "mark": mark, "note": note})

    # ---- live analysis ---------------------------------------------------
    def stop_analysis(self):
        if self.analysis is not None:
            try:
                self.analysis.stop()
            except Exception:  # noqa: BLE001
                pass
            self.analysis = None

    def pump_analysis(self):
        if self.analysis is None:
            return
        now = time.time()
        if now - self.last_post < POST_EVERY:
            return
        moves = Coach.moves_from(self.an_board, self.analysis.multipv)
        if not moves:
            return
        depth = min(m["depth"] for m in moves)
        done = now - self.an_started >= self.max_think
        sig = (tuple(m["san"] for m in moves), depth)
        if sig == self.last_sig and not done:
            return
        self.last_sig, self.last_post = sig, now
        threat_text, threat_move = self.threat
        best = moves[0]
        self.last_advice = (self.an_board.fen(), best["score"], best["san"], best["move"])
        self.add_point(self.an_board.fen(), self.label_last(self.an_board), win_pct(best["score"]))
        self.post(**self.base, status=f"Your move  ·  depth {depth}" + ("  ·  done" if done else ""),
                  threat=threat_text,
                  threat_move=(threat_move.from_square, threat_move.to_square) if threat_move else None,
                  eval_score=(cp(best["score"]), fmt(best["score"])), wdl=best["wdl"],
                  moves=[{"san": m["san"], "score": fmt(m["score"]), "from": m["move"].from_square,
                          "to": m["move"].to_square,
                          "piece": self.an_board.piece_at(m["move"].from_square).piece_type,
                          "why": explain(self.an_board, m["move"], m["score"], threat_move)}
                         for m in moves], keep_rating=True)
        if done:
            self.stop_analysis()


class App:
    W = 404          # window width
    PAD = 16

    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.worker = Worker(self.q)
        self.state = {}
        self.hidden = False
        self.hint = tk.BooleanVar(value=False)
        self.arrows_on = tk.BooleanVar(value=True)
        self.think = 10
        self.region = None
        self.status_text = "Starting…"
        self.keyhint = "⌥ Space hides or shows the advice"
        root.title("Pawn Hub")
        try:
            self.icon = tk.PhotoImage(file=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                        "assets", "icon.png"))
            root.iconphoto(True, self.icon)
            self.small_icon = tk.PhotoImage(file=os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "assets", "mark-34.png"))
        except tk.TclError:
            pass
        root.configure(bg=BG)
        root.attributes("-topmost", True)
        root.resizable(False, False)
        self.ui = tk.Canvas(root, width=self.W, height=600, bg=BG, highlightthickness=0)
        self.ui.pack()
        self.build_overlay()
        root.bind("<Option-space>", lambda e: self.toggle_hidden())
        root.after(400, self.mac_setup)
        self.draw()
        root.after(100, self.pump)
        root.protocol("WM_DELETE_WINDOW", self.quit)

    def set_status(self, text):
        self.status_text = text
        self.draw()

    # ---- the see-through layer over the real board ------------------------
    def build_overlay(self):
        o = tk.Toplevel(self.root)
        o.title(OVERLAY_TITLE)
        o.overrideredirect(True)
        o.geometry("1x1+0+0")
        try:
            o.attributes("-transparent", True)
            o.configure(bg="systemTransparent")
            cbg = "systemTransparent"
        except tk.TclError:     # not macOS
            cbg = BG
        o.attributes("-topmost", True)
        self.ov = o
        self.ocv = tk.Canvas(o, bg=cbg, highlightthickness=0)
        self.ocv.pack(fill="both", expand=True)

    def mac_setup(self):
        try:
            self.ov.update_idletasks()
            self.worker.cap.below_window = macos.make_click_through(OVERLAY_TITLE)
        except Exception:  # noqa: BLE001
            self.worker.cap.below_window = 0
        if not self.worker.cap.below_window:
            self.arrows_on.set(False)      # arrows would get in the way of reading the board
        try:
            if macos.HAVE_MAC:
                self.hotkey = macos.add_hotkey(lambda: self.root.after(0, self.toggle_hidden))
                if not macos.accessibility_ok(prompt=True):
                    self.keyhint = "⌥ Space needs Accessibility permission for Terminal"
        except Exception:  # noqa: BLE001
            self.keyhint = "⌥ Space works while this window is in front"
        self.worker.start()       # start watching only once captures skip the arrows
        self.draw()

    # ---- arrows (mini board and real board) ---------------------------------
    @staticmethod
    def sq_xy(sq, wb, q, ox=0, oy=0):
        f, rk = chess.square_file(sq), chess.square_rank(sq)
        c, r = (f, 7 - rk) if wb else (7 - f, rk)
        return ox + c * q, oy + r * q

    def draw_arrows(self, cv, q, wb, moves, threat_move, hint, ox=0, oy=0):
        if hint and moves:
            x, y = self.sq_xy(moves[0]["from"], wb, q, ox, oy)
            cv.create_oval(x + q * .06, y + q * .06, x + q * .94, y + q * .94,
                           outline=ARROWS[0], width=max(3, q * .09))
            return
        if threat_move:
            x0, y0 = self.sq_xy(threat_move[0], wb, q, ox, oy)
            x1, y1 = self.sq_xy(threat_move[1], wb, q, ox, oy)
            cv.create_line(x0 + q / 2, y0 + q / 2, x1 + q / 2, y1 + q / 2, fill=RED,
                           width=max(2, q * .07), dash=(8, 6), arrow="last",
                           arrowshape=(q * .3, q * .34, q * .14))
        for i, m in reversed(list(enumerate(moves))):
            x0, y0 = self.sq_xy(m["from"], wb, q, ox, oy)
            x1, y1 = self.sq_xy(m["to"], wb, q, ox, oy)
            w = q * (.16, .12, .09)[i]
            cv.create_line(x0 + q / 2, y0 + q / 2, x1 + q / 2, y1 + q / 2, fill=ARROWS[i], width=w,
                           arrow="last", arrowshape=(w * 2.2, w * 2.5, w * 1.1), capstyle="round")

    # ---- small drawing helpers ----------------------------------------------
    @staticmethod
    def rrect(cv, x0, y0, x1, y1, r, **kw):
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
               x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return cv.create_polygon(pts, smooth=True, **kw)

    def button(self, x, y, text, cmd, primary=False, w=None):
        """Pill button; returns its right edge."""
        cv = self.ui
        f = tkfont.Font(family=FONT, size=12, weight="bold")
        w = w or f.measure(text) + 24
        tag = f"btn{x}_{y}"
        fill, hover, ink = (GREEN, "#4fe093", "#0b1a12") if primary else (CARD2, LINE, INK)
        body = self.rrect(cv, x, y, x + w, y + 32, 16, fill=fill, outline="", tags=tag)
        cv.create_text(x + w / 2, y + 16, text=text, font=(FONT, 12, "bold"), fill=ink, tags=tag)
        cv.tag_bind(tag, "<Button-1>", lambda e: cmd())
        cv.tag_bind(tag, "<Enter>", lambda e: (cv.itemconfig(body, fill=hover), cv.config(cursor="hand2")))
        cv.tag_bind(tag, "<Leave>", lambda e: (cv.itemconfig(body, fill=fill), cv.config(cursor="")))
        return x + w

    def switch(self, x, y, text, var):
        cv = self.ui
        tag = f"sw{x}_{y}"
        on = var.get()
        self.rrect(cv, x, y + 2, x + 38, y + 24, 11, fill=GREEN if on else LINE, outline="", tags=tag)
        kx = x + 27 if on else x + 11
        cv.create_oval(kx - 8, y + 5, kx + 8, y + 21, fill="#ffffff", outline="", tags=tag)
        t = cv.create_text(x + 48, y + 13, text=text, anchor="w", font=(FONT, 13), fill=INK, tags=tag)
        cv.tag_bind(tag, "<Button-1>", lambda e: (var.set(not var.get()), self.draw()))
        cv.tag_bind(tag, "<Enter>", lambda e: cv.config(cursor="hand2"))
        cv.tag_bind(tag, "<Leave>", lambda e: cv.config(cursor=""))
        return cv.bbox(t)[2]

    def pill(self, x, y, text, fg, bg, size=11, anchor="w"):
        cv = self.ui
        f = tkfont.Font(family=FONT, size=size, weight="bold")
        w = f.measure(text) + 18
        x0 = x if anchor == "w" else x - w
        self.rrect(cv, x0, y, x0 + w, y + 22, 11, fill=bg, outline="")
        cv.create_text(x0 + w / 2, y + 11, text=text, font=(FONT, size, "bold"), fill=fg)
        return x0 + w

    # ---- the whole side window -----------------------------------------------
    def mode(self):
        s = self.status_text
        if s.startswith("Your move"):
            return "Your move", GREEN
        if s.startswith("Thinking"):
            return "Thinking", GREEN
        if s.startswith("Bot"):
            return "Bot's turn", BLUE
        if s.startswith("Game over"):
            return "Game over", MUTED
        if s.startswith("Paused"):
            return "Paused", MUTED
        return "Setting up", AMBER

    def draw(self):
        st = self.state
        cv, P, W = self.ui, self.PAD, self.W
        cv.delete("all")
        wb = st.get("white_bottom", True)
        board = chess.Board(st["fen"]) if st.get("fen") else chess.Board()
        moves = [] if self.hidden else (st.get("moves") or [])
        threat_move = None if self.hidden else st.get("threat_move")
        hint = self.hint.get()

        # header
        y = 16
        tx = P
        if getattr(self, "small_icon", None):
            cv.create_image(P - 2, y + 16, image=self.small_icon, anchor="w")
            tx = P + 38
        t = cv.create_text(tx, y, text="Pawn", anchor="nw", font=(FONT, 21, "bold"), fill=INK)
        cv.create_text(cv.bbox(t)[2], y, text="Hub", anchor="nw", font=(FONT, 21, "bold"), fill=GREEN)
        label, colour = self.mode()
        f = tkfont.Font(family=FONT, size=12, weight="bold")
        pw = f.measure(label) + 34
        self.rrect(cv, W - P - pw, y + 2, W - P, y + 28, 13, fill=CARD2, outline="")
        cv.create_oval(W - P - pw + 11, y + 11, W - P - pw + 19, y + 19, fill=colour, outline="")
        cv.create_text(W - P - pw + 25, y + 15, text=label, anchor="w", font=(FONT, 12, "bold"), fill=INK)
        detail = self.status_text
        if detail.startswith("Your move"):
            detail = detail.replace("Your move  ·  ", "Searching ").replace("  ·  done", ", finished") + \
                     f"  ·  up to {self.think} s"
        t = cv.create_text(P, y + 38, text=detail, anchor="nw", width=W - 2 * P,
                           font=(FONT, 12), fill=MUTED)
        y = cv.bbox(t)[3] + 14

        # hero: win-chance dial + mini board
        wdl, ev = st.get("wdl"), st.get("eval_score")
        self.rrect(cv, P, y, W - P, y + 236, 18, fill=CARD, outline="")
        cx, cy, rad = P + 72, y + 104, 54
        cv.create_oval(cx - rad, cy - rad, cx + rad, cy + rad, outline=LINE, width=11)
        if wdl:
            win = wdl[0]
            col = GREEN if win >= 60 else (RED if win <= 40 else AMBER)
            if win > 0:
                cv.create_arc(cx - rad, cy - rad, cx + rad, cy + rad, start=90, extent=-3.599 * win,
                              style="arc", outline=col, width=11)
            cv.create_text(cx, cy - 6, text=f"{win}%", font=(FONT, 28, "bold"), fill=INK)
            cv.create_text(cx, cy + 22, text="win chance", font=(FONT, 11), fill=MUTED)
            verdict = ("You're winning" if win >= 75 else "You're better" if win >= 60 else
                       "About even" if win > 40 else "You're worse" if win > 25 else "You're losing")
            cv.create_text(cx, y + 182, text=verdict, font=(FONT, 13, "bold"), fill=col)
            if ev:
                cv.create_text(cx, y + 204, text=f"eval {ev[1]}", font=(MONO, 11), fill=MUTED)
        else:
            cv.create_text(cx, cy - 4, text="–", font=(FONT, 28, "bold"), fill=MUTED)
            cv.create_text(cx, cy + 22, text="win chance", font=(FONT, 11), fill=MUTED)
        q, bx, by = 25, W - P - 12 - 200, y + 18
        last = st.get("last_move")
        for sq in chess.SQUARES:
            x, yy = self.sq_xy(sq, wb, q, bx, by)
            light = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
            fill = LIGHT if light else DARK
            if last and sq in (last.from_square, last.to_square):
                fill = "#f2d675" if light else "#c9a94a"
            cv.create_rectangle(x, yy, x + q, yy + q, fill=fill, width=0)
        for sq, p in board.piece_map().items():
            x, yy = self.sq_xy(sq, wb, q, bx, by)
            s = p.symbol().lower()
            mx, my = x + q / 2, yy + q / 2 + 1
            if p.color == chess.WHITE:
                cv.create_text(mx, my, text=GLYPH[s], fill="#ffffff", font=("Apple Symbols", 21))
                cv.create_text(mx, my, text=OUTLINE[s], fill="#111111", font=("Apple Symbols", 21))
            else:
                cv.create_text(mx, my, text=GLYPH[s], fill="#111111", font=("Apple Symbols", 21))
        self.draw_arrows(cv, q, wb, moves, threat_move, hint, bx, by)
        y += 236 + 12

        # opening, threat, rating
        if st.get("opening"):
            x = self.pill(P, y, "Opening", MUTED, CARD2)
            cv.create_text(x + 8, y + 11, text=st["opening"], anchor="w", font=(FONT, 13), fill=INK)
            y += 32
        if st.get("threat") and not self.hidden:
            t = cv.create_text(P + 24, y + 30, text=st["threat"], anchor="nw", width=W - 2 * P - 40,
                               font=(FONT, 13, "bold"), fill=INK)
            h = cv.bbox(t)[3] - y + 12
            bg = self.rrect(cv, P, y, W - P, y + h, 14, fill="#3a1b1d", outline="")
            cv.create_rectangle(P, y + 10, P + 4, y + h - 10, fill=RED, width=0)
            cv.create_text(P + 24, y + 12, text="Watch out", anchor="nw", font=(FONT, 11, "bold"), fill=RED)
            cv.tag_lower(bg)
            y += h + 10
        rt = st.get("rating")
        if rt:
            colour = RATING_COLOURS.get(rt[0], INK)
            x = self.pill(P, y, rt[0], "#0b1012", colour)
            san = rt[1].split(":")[0]
            text = f"You played {san}"
            if "best was " in rt[1]:
                text = f"{san}  ·  best was {rt[1].split('best was ')[1].rstrip(')')}"
            cv.create_text(x + 8, y + 11, text=text, anchor="w", font=(FONT, 13), fill=INK,
                           width=W - P - x - 8)
            y += 34

        # move cards
        cv.create_text(P, y + 4, text="Best moves", anchor="nw", font=(FONT, 12, "bold"), fill=MUTED)
        y += 28
        if self.hidden and st.get("moves"):
            self.rrect(cv, P, y, W - P, y + 76, 16, fill=CARD, outline="")
            cv.create_text(W / 2, y + 28, text="Advice hidden", font=(FONT, 16, "bold"), fill=INK)
            cv.create_text(W / 2, y + 52, text="Press ⌥ Space to show it", font=(FONT, 12), fill=MUTED)
            y += 86
        elif not moves:
            msg = {"Bot's turn": "Waiting for the bot to move…",
                   "Thinking": "Thinking…"}.get(label, "Moves show up here on your turn.")
            self.rrect(cv, P, y, W - P, y + 60, 16, fill=CARD, outline="")
            cv.create_text(W / 2, y + 30, text=msg, font=(FONT, 13), fill=MUTED)
            y += 70
        else:
            for i, m in enumerate(moves[:1] if hint else moves):
                top = y
                cv.create_oval(P + 14, y + 14, P + 42, y + 42, fill=ARROWS[i], outline="")
                cv.create_text(P + 28, y + 28, text=str(i + 1), font=(FONT, 13, "bold"), fill="#0b1012")
                main = f"Move your {chess.piece_name(m['piece'])}" if hint else m["san"]
                cv.create_text(P + 56, y + 28, text=main, anchor="w",
                               font=(FONT, 17 if hint else 21, "bold"), fill=INK)
                if not hint:
                    sc = m["score"]
                    good = not sc.startswith("-")
                    self.pill(W - P - 14, y + 17, sc, GREEN if good else RED, CARD2, size=12, anchor="e")
                    t = cv.create_text(P + 56, y + 48, text=m["why"], anchor="nw", width=W - 2 * P - 72,
                                       font=(FONT, 12), fill=MUTED)
                    bottom = cv.bbox(t)[3] + 14
                else:
                    bottom = y + 56
                card = self.rrect(cv, P, top, W - P, bottom, 16, fill=CARD,
                                  outline=ARROWS[0] if i == 0 else "", width=1.5 if i == 0 else 0)
                cv.tag_lower(card)
                y = bottom + 8

        # controls
        y += 8
        cv.create_line(P, y, W - P, y, fill=LINE)
        y += 14
        x = self.switch(P, y, "Arrows on board", self.arrows_on)
        self.switch(x + 22, y, "Hint mode", self.hint)
        y += 38
        cv.create_text(P, y + 12, text="Think up to", anchor="w", font=(FONT, 12), fill=MUTED)
        x = P + 92
        for secs in (5, 10, 20, 30):
            tag = f"think{secs}"
            sel = secs == self.think
            self.rrect(cv, x, y, x + 56, y + 26, 13, fill=GREEN if sel else CARD2, outline="", tags=tag)
            cv.create_text(x + 28, y + 13, text=f"{secs} s", font=(FONT, 12, "bold"),
                           fill="#0b1a12" if sel else INK, tags=tag)
            cv.tag_bind(tag, "<Button-1>", lambda e, s=secs: self.set_think(s))
            x += 62
        y += 40
        rows = [[("Game review", self.show_review, True),
                 ("Resume" if self.worker.paused else "Pause", self.toggle_pause, False)],
                [("Pick board", self.pick, False), ("Re-learn", self.relearn, False),
                 ("Flip", self.flip, False)]]
        for row in rows:
            bw = (W - 2 * P - 6 * (len(row) - 1)) / len(row)
            x = P
            for text, cmd, primary in row:
                x = self.button(x, y, text, cmd, primary, w=bw) + 6
            y += 40
        y -= 40
        y += 46
        cv.create_text(P, y, text=self.keyhint, anchor="nw", font=(FONT, 11), fill=MUTED)
        y += 28
        cv.config(height=y)

        # arrows on the real board
        self.ocv.delete("all")
        if self.region:
            x0, y0, x1, y1 = self.region
            self.ov.geometry(f"{x1 - x0}x{y1 - y0}+{x0}+{y0}")
            if self.arrows_on.get():
                self.draw_arrows(self.ocv, (x1 - x0) / 8, wb, moves, threat_move, hint)

    # ---- messages from the worker ------------------------------------------
    def pump(self):
        changed = False
        while True:
            try:
                msg = self.q.get_nowait()
            except queue.Empty:
                break
            if "error" in msg:
                messagebox.showerror("Pawn Hub", msg["error"])
                continue
            if "status" in msg:
                self.status_text = msg["status"]
                changed = True
            if "region" in msg:
                self.region = msg["region"]
                changed = True
            if "fen" in msg:
                msg.pop("keep_rating", None)
                if msg.get("rating") is None and not msg["fen"].startswith(START_FEN):
                    msg["rating"] = self.state.get("rating")
                self.state = msg
                changed = True
                if msg.get("review"):
                    self.show_review()
        if changed:
            self.draw()
        try:   # tell the worker where this window is, so it isn't mistaken for the board
            self.worker.mask = (self.root.winfo_rootx(), self.root.winfo_rooty(),
                                self.root.winfo_width(), self.root.winfo_height())
        except tk.TclError:
            pass
        self.root.after(100, self.pump)

    # ---- buttons -------------------------------------------------------------
    def set_think(self, secs):
        self.think = secs
        self.worker.max_think = float(secs)
        self.draw()

    def pick(self):
        RegionPicker(self.root, self.on_region)

    def on_region(self, region):
        self.worker.region = region
        self.worker.lost = False
        self.region = region
        if not self.worker.rec:
            self.worker.calibrate_request = True
        self.set_status("Got it. Reading the board…")

    def relearn(self):
        self.worker.calibrate_request = True
        self.set_status("Learning your pieces… (the board must show the starting position)")

    def flip(self):
        self.worker.white_bottom = not self.worker.white_bottom
        self.worker.reset_request = True
        self.set_status("Flipped. Re-reading the board…")

    def toggle_pause(self):
        self.worker.paused = not self.worker.paused
        self.set_status("Paused." if self.worker.paused else "Watching…")

    def toggle_hidden(self):
        self.hidden = not self.hidden
        self.draw()

    def show_review(self):
        ReviewWindow(self.root, list(self.worker.review), list(self.worker.timeline))

    def quit(self):
        self.worker.running = False
        self.worker.stop_analysis()
        if self.worker.coach:
            self.worker.coach.close()
        self.root.destroy()


class ReviewWindow:
    """Win-chance graph for the whole game, plus your mistakes."""
    W, GH, GPAD = 620, 220, 44

    def __init__(self, root, entries, timeline):
        self.points = timeline
        self.entries = entries
        w = tk.Toplevel(root)
        w.title("Game review")
        w.configure(bg=BG)
        w.attributes("-topmost", True)
        self.cv = tk.Canvas(w, width=self.W, height=600, bg=BG, highlightthickness=0)
        self.cv.pack()
        self.selected = None
        self.draw()
        self.cv.bind("<Button-1>", self.click)

    def gx(self, i):
        n = max(1, len(self.points) - 1)
        return 16 + self.GPAD + (self.W - 32 - 2 * self.GPAD) * i / n

    def gy(self, win):
        return self.top + 20 + (self.GH - 40) * (100 - win) / 100

    def draw(self):
        cv, P, W = self.cv, 16, self.W
        cv.delete("all")
        cv.create_text(P, 16, text="Game review", anchor="nw", font=(FONT, 21, "bold"), fill=INK)
        cv.create_text(P, 48, text="Your win chance, move by move. Click the graph to see any move.",
                       anchor="nw", font=(FONT, 12), fill=MUTED)
        # summary chips
        counts = {}
        for e in self.entries:
            counts[e["label"]] = counts.get(e["label"], 0) + 1
        x = P
        for k in ("Best", "Good", "Inaccuracy", "Mistake", "Blunder"):
            if counts.get(k):
                x = self._chip(x, 76, k, counts[k])
        # graph card
        self.top = 112
        App.rrect(cv, P, self.top, W - P, self.top + self.GH, 18, fill=CARD, outline="")
        for pct in (0, 50, 100):
            y = self.gy(pct)
            cv.create_line(P + self.GPAD, y, W - P - self.GPAD, y, fill=LINE, dash=(4, 4) if pct == 50 else ())
            cv.create_text(P + self.GPAD - 8, y, text=f"{pct}%", fill=MUTED, anchor="e", font=(FONT, 10))
        Pts = self.points
        if len(Pts) >= 2:
            pts = [(self.gx(i), self.gy(p["win"])) for i, p in enumerate(Pts)]
            y50 = self.gy(50)
            for (x0, y0), (x1, y1), a, b in zip(pts, pts[1:], Pts, Pts[1:]):
                tint = "#1d3a2b" if a["win"] + b["win"] >= 100 else "#3a1d1f"
                cv.create_polygon(x0, y50, x0, y0, x1, y1, x1, y50, fill=tint, outline="")
            cv.create_line(pts, fill=GREEN, width=3, joinstyle="round")
            drop, turn = max((Pts[i - 1]["win"] - Pts[i]["win"], i) for i in range(1, len(Pts)))
            if drop >= 15:
                x, y = pts[turn - 1]
                cv.create_text(x, y - 14, text="Turning point", fill=RED, anchor="s",
                               font=(FONT, 11, "bold"))
            for i, p in enumerate(Pts):
                if p.get("mark") in ("Inaccuracy", "Mistake", "Blunder"):
                    x, y = pts[i]
                    cv.create_oval(x - 6, y - 6, x + 6, y + 6, fill=RATING_COLOURS[p["mark"]], outline=CARD, width=2)
            if self.selected is not None:
                x, y = pts[self.selected]
                cv.create_line(x, self.top + 10, x, self.top + self.GH - 10, fill=MUTED)
                cv.create_oval(x - 5, y - 5, x + 5, y + 5, fill=INK, outline="")
        else:
            cv.create_text(W / 2, self.top + self.GH / 2, text="Play a few moves first.", fill=MUTED,
                           font=(FONT, 13))
        y = self.top + self.GH + 10
        if self.selected is not None:
            p = Pts[self.selected]
            note = f"  ·  {p['note']}" if p.get("note") else ""
            cv.create_text(P, y, text=f"{p['label']}: win chance {p['win']}%{note}", anchor="nw",
                           font=(FONT, 13, "bold"), fill=INK)
        y += 34
        # mistakes, worst first
        bad = sorted([e for e in self.entries if e["label"] in ("Inaccuracy", "Mistake", "Blunder")],
                     key=lambda e: -e["loss"])
        cv.create_text(P, y, text="What to learn from" if bad else "No mistakes. Clean game!",
                       anchor="nw", font=(FONT, 12, "bold"), fill=MUTED)
        y += 26
        for e in bad[:8]:
            App.rrect(cv, P, y, W - P, y + 48, 14, fill=CARD, outline="")
            x = self._chip(P + 12, y + 13, e["label"], None)
            cv.create_text(x + 6, y + 24, anchor="w", font=(FONT, 13), fill=INK,
                           text=f"Move {e['move_no']}: {e['san']}   →   better was {e['best']}")
            cv.create_text(W - P - 14, y + 24, anchor="e", font=(MONO, 12), fill=RED,
                           text="allows mate" if e["loss"] >= 5000 else f"-{min(e['loss'], 999) / 100:.1f}")
            y += 56
        cv.config(height=y + 10)

    def _chip(self, x, y, label, count):
        cv = self.cv
        text = label if count is None else f"{count} {label.lower()}"
        f = tkfont.Font(family=FONT, size=12, weight="bold")
        w = f.measure(text) + 18
        App.rrect(cv, x, y, x + w, y + 22, 11, fill=RATING_COLOURS[label], outline="")
        cv.create_text(x + w / 2, y + 11, text=text, font=(FONT, 12, "bold"), fill="#0b1012")
        return x + w + 6

    def click(self, e):
        if len(self.points) < 2 or not (self.top <= e.y <= self.top + self.GH):
            return
        n = len(self.points) - 1
        span = self.W - 32 - 2 * self.GPAD
        self.selected = max(0, min(n, round((e.x - 16 - self.GPAD) / span * n)))
        self.draw()


class RegionPicker:
    """Backup: dim the screen and drag a box around the board yourself."""

    def __init__(self, root, done):
        self.done = done
        self.top = tk.Toplevel(root)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        self.top.geometry(f"{sw}x{sh}+0+0")
        self.top.overrideredirect(True)
        self.top.attributes("-alpha", 0.35)
        self.top.attributes("-topmost", True)
        self.cv = tk.Canvas(self.top, bg="black", highlightthickness=0, cursor="crosshair")
        self.cv.pack(fill="both", expand=True)
        self.cv.create_text(sw // 2, 80, fill="white", font=("Helvetica", 24, "bold"),
                            text="Drag from the board's top-left corner to its bottom-right  ·  Esc to cancel")
        self.start = None
        self.rect = None
        self.cv.bind("<ButtonPress-1>", self.press)
        self.cv.bind("<B1-Motion>", self.drag)
        self.cv.bind("<ButtonRelease-1>", self.release)
        self.top.bind("<Escape>", lambda e: self.top.destroy())
        self.top.focus_force()

    def press(self, e):
        self.start = (e.x_root, e.y_root, e.x, e.y)

    def drag(self, e):
        if not self.start:
            return
        if self.rect:
            self.cv.delete(self.rect)
        side = max(abs(e.x - self.start[2]), abs(e.y - self.start[3]))
        self.rect = self.cv.create_rectangle(self.start[2], self.start[3], self.start[2] + side,
                                             self.start[3] + side, outline="#2fbf71", width=3)

    def release(self, e):
        if not self.start:
            return
        x0, y0 = self.start[0], self.start[1]
        side = max(abs(e.x_root - x0), abs(e.y_root - y0))
        self.top.destroy()
        if side < 80:
            messagebox.showerror("Pawn Hub", "That box is too small. Try again.")
            return
        self.done((x0, y0, x0 + side, y0 + side))


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
