"""Plain-English reasons for a move, worked out from the position itself."""
import chess

VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
CENTER = {chess.D4, chess.E4, chess.D5, chess.E5, chess.C4, chess.C5}


def _name(piece_type):
    return chess.piece_name(piece_type)


def _join(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def explain(board, move, score=None, threat_move=None):
    """One short reason (two at most) why `move` is good for the side to move.

    score: PovScore from the mover's side (to spot forced mates).
    threat_move: the bot's threat in this position, if any (a move on the
    board where the bot moves next), so we can say a move stops it.
    """
    me, opp = board.turn, not board.turn
    piece = board.piece_at(move.from_square)
    if piece is None:
        return ""
    pname = _name(piece.piece_type)
    captured = board.piece_at(move.to_square)
    if captured is None and board.is_en_passant(move):
        captured = chess.Piece(chess.PAWN, opp)
    castle = board.is_castling(move)
    check = board.gives_check(move)
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return "Checkmate!"

    reasons = []
    if score is not None and score.is_mate() and score.mate() > 0:
        n = score.mate()
        reasons.append("Forces checkmate next move" if n == 1 else f"Forces checkmate in {n} moves")

    moved_value = VALUE[move.promotion or piece.piece_type]
    safe = not after.is_attacked_by(opp, move.to_square)
    if captured:
        cname = _name(captured.piece_type)
        cv = VALUE[captured.piece_type]
        if safe:
            reasons.append(f"Wins the {cname} for free" if cv > 1 else "Wins a free pawn")
        elif cv > VALUE[piece.piece_type]:
            reasons.append(f"Wins material: your {pname} for their {cname}")
        elif cv == VALUE[piece.piece_type]:
            reasons.append(f"Trades {pname}s" if captured.piece_type == piece.piece_type
                           else f"Trades your {pname} for their {cname}")
        elif score is not None and _cp(score) > 50:
            reasons.append(f"Sacrifices the {pname} for a strong attack")

    if move.promotion:
        reasons.append(f"Promotes the pawn to a {_name(move.promotion)}")

    # What the moved piece hits now
    targets = []
    for sq in after.attacks(move.to_square):
        p = after.piece_at(sq)
        if p is None or p.color != opp:
            continue
        if p.piece_type == chess.KING:
            targets.insert(0, "king")
        elif VALUE[p.piece_type] > moved_value or (not after.is_attacked_by(opp, sq) and VALUE[p.piece_type] >= 3):
            targets.append(_name(p.piece_type))
    if len(targets) >= 2 and (safe or check):
        reasons.append(f"Forks the {_join(targets)}")

    # New pins made by this move
    for sq in chess.SQUARES:
        p = after.piece_at(sq)
        if p is None or p.color != opp or p.piece_type == chess.KING:
            continue
        if after.is_pinned(opp, sq) and not board.is_pinned(opp, sq) \
                and move.to_square in after.pin(opp, sq):
            reasons.append(f"Pins the {_name(p.piece_type)} to the king")
            break

    if threat_move is not None:
        if threat_move.from_square == move.to_square and captured:
            reasons.append("Takes the piece that was threatening you")
        elif threat_move.to_square == move.from_square:
            reasons.append(f"Moves your {pname} out of danger")
        elif not _still_works(after, threat_move):
            reasons.append("Stops the bot's threat")

    if check and len(targets) < 2:
        reasons.append("Checks the king")
    elif len(targets) == 1 and not captured and safe:
        reasons.append(f"Attacks the {targets[0]}")

    if castle:
        reasons.append("Castles: king to safety, rook into play")
    opening = board.fullmove_number <= 12 and len(board.piece_map()) >= 24
    if piece.piece_type in (chess.KNIGHT, chess.BISHOP) and opening \
            and chess.square_rank(move.from_square) == (0 if me == chess.WHITE else 7):
        reasons.append(f"Develops the {pname}")
    if piece.piece_type == chess.PAWN and move.to_square in CENTER and opening:
        reasons.append("Takes space in the center")

    if not reasons:
        if score is not None and _cp(score) >= 150:
            reasons.append("Keeps your winning position under control")
        elif piece.piece_type == chess.KING:
            reasons.append("Improves your king's position")
        elif piece.piece_type == chess.PAWN:
            reasons.append("Improves your pawn structure")
        else:
            reasons.append(f"Puts the {pname} on a better square")
    out = reasons[:2]
    return "; ".join([out[0]] + [r[0].lower() + r[1:] for r in out[1:]])


def _cp(score):
    return score.score(mate_score=10000)


def _still_works(after, threat):
    """Is the bot's threatened move still legal and still winning something?"""
    if threat not in after.legal_moves:
        return False
    target = after.piece_at(threat.to_square)
    if target is None:
        return after.gives_check(threat)
    attacker = after.piece_at(threat.from_square)
    defended = after.is_attacked_by(not after.turn, threat.to_square)
    return not defended or VALUE[target.piece_type] > VALUE[attacker.piece_type]
