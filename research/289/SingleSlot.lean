import Std
set_option warningAsError true
namespace SingleSlot
inductive Client | a | b deriving DecidableEq, Repr
abbrev Slot := Option (Client × Nat)
inductive Event | idle | submit | pending | receive (n : Nat) deriving DecidableEq, Repr
def put (s : Slot) (owner : Client) (value : Nat) : Slot :=
  match s with
  | none => some (owner,value)
  | some _ => s
def consume (_s : Slot) : Slot := none
def visible (s : Slot) : Option Nat := s.map Prod.snd
-- Even an ideal single-slot device which rejects a new submit while full
-- does not enforce which reader may consume the slot.
theorem reject_full (owner : Client) (v w : Nat) :
    put (some (owner,v)) .b w = some (owner,v) := rfl
def own : Slot := put none .a 25
def foreign : Slot := put (consume own) .b 25
theorem distinct_origin : own ≠ foreign := by decide
theorem same_payload : visible own = visible foreign := by decide
def observation (s : Slot) : List Event :=
  [.idle,.submit,.pending] ++ (match visible s with | none => [] | some v => [.receive v])
theorem indistinguishable : observation own = observation foreign := by decide
#print axioms indistinguishable
#print axioms distinct_origin
end SingleSlot
