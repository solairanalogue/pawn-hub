# Pawn Hub (Mac)

Watches the chess board on your screen and helps you beat chess.com bots:

- **Arrows on the real board**: your top 3 moves (green = best, then blue, orange), drawn
  right on chess.com. A dashed red arrow shows what the bot is threatening. Clicks go straight through.
- **Finds the board by itself.** If you move or resize the browser, it finds it again.
- **⌥ Option + Space** hides or shows the advice, so you can look for the move yourself first.
- **Why each move is good**, e.g. "Forks the king and rook" or "Pins the knight to the king".
- **Win chance**, eval bar, threat alerts, opening name, and a rating for every move you play.
- **Keeps thinking** while it's your turn, so the longer you wait, the stronger the advice
  (up to the Max think time).
- **Game review** with a win-chance graph: mistakes are dots, the turning point is marked,
  and you can click any point to see that move.

## Fair play

Use Pawn Hub only in games against computer bots. Using engine help in games against
real people breaks chess.com's Fair Play rules and gets accounts closed.

## Install (once)

1. Install Homebrew if you don't have it: https://brew.sh
2. Double-click `run.command`. If macOS blocks it, right-click it → **Open** → **Open**.
   The first run installs everything (a minute or two).
3. Give Terminal two permissions in **System Settings → Privacy & Security**:
   - **Screen & System Audio Recording** → turn on **Terminal** (so it can see the board)
   - **Accessibility** → turn on **Terminal** (for the ⌥ Space shortcut)

   Then quit Terminal (⌘Q) and double-click `run.command` again.

## Use it

1. Open chess.com and start a game against a bot. **Don't move yet the first time**,
   so the app can learn what your pieces look like. It finds the board and learns the pieces by itself.
2. Play. After each bot move, arrows appear on the board within a second and get
   stronger while you think.

Keep the helper's own window off the board.

## Buttons

- **Pick board**: backup if it can't find the board. Drag a box around the 8×8 squares.
- **Re-learn pieces**: after changing piece set or board theme (start a new game first).
- **Flip**: if it guessed your colour wrong (e.g. you started the app mid-game).
- **Arrows on board**: turn the on-board arrows off and use only this window.
- **Hint mode**: only circles the piece to move.
- **Max think**: how long Stockfish keeps thinking on each move (2–30 seconds).

## If something's off

- "Looking for a chess board…" never ends: make the board bigger, or use **Pick board**.
- Wrong pieces: **Re-learn pieces** from a fresh starting position. 2D piece sets read best.
- Arrows in the wrong place: click **Pick board** and drag a box exactly around the squares.
