// Keep the fields stored by the Python port, including token spans.
const { readFileSync } = require("node:fs");
const { parseHoi4File } = require(process.argv[2]);
const { source, closeBlocksAtEof } = JSON.parse(readFileSync(0, "utf8"));

// JavaScript indexes UTF-16 code units, Python indexes code points.
const offsets = [0];
let units = 0;
let points = 0;
for (const character of source) {
    units += character.length;
    offsets[units] = ++points;
}

function token(t) {
    return t && { ...t, start: offsets[t.start], end: offsets[t.end] };
}

function node(n) {
    return {
        name: n.name,
        operator: n.operator,
        value: Array.isArray(n.value) ? n.value.map(node) : n.value,
        value_attachment: n.valueAttachment,
        name_token: token(n.nameToken),
        value_end_token: token(n.valueEndToken),
    };
}

try {
    const tree = parseHoi4File(source, "", { closeBlocksAtEof });
    process.stdout.write(JSON.stringify(node(tree)));
} catch (error) {
    if (error.name !== "UserError") throw error;
    process.stdout.write(JSON.stringify({ error: error.message }));
}
