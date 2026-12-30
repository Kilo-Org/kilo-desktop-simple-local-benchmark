def labels(values):
	return [v.strip() for v in values if v]
 
assert labels([" ok ", "", "  ", "0"]) == ["ok", "0"]
assert labels([]) == []
assert labels([" b ", " a ", " b "]) == ["b", "a", "b"]
