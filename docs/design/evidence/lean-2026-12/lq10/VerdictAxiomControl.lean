-- Negative control for lean-verdict; not imported by the main library module.
namespace VerdictControl

axiom assumedTrue : True

theorem byAxiom : True := assumedTrue

end VerdictControl
