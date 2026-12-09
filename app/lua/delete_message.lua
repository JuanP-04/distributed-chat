-- KEYS[1] = room:{id}:seq
-- KEYS[2] = room:{id}:history
-- KEYS[3] = rooms
--
-- ARGV[1] = room_id
-- ARGV[2] = msg_id
-- ARGV[3] = user
-- ARGV[4] = channel (room:{id}:events)

if not redis.call("ZSCORE", KEYS[3], ARGV[1]) then
    return {"ROOM_NOT_FOUND", ""}
end

local msg_id = tonumber(ARGV[2])
local entries = redis.call("ZRANGEBYSCORE", KEYS[2], msg_id, msg_id)

if #entries == 0 then
    return {"MSG_NOT_FOUND", ""}
end

local raw_entry = entries[1]
local msg = cjson.decode(raw_entry)

if msg.user ~= ARGV[3] then
    return {"FORBIDDEN", ""}
end

if msg.deleted == true then
    return {"ALREADY_DELETED", raw_entry}
end

local delete_seq = redis.call("INCR", KEYS[1]) -- incrementa o seq da sala e retorna o valor atual

-- altera o conteudo da mensagem para indicar que foi deletada
msg.deleted = true
msg.text = cjson.null
msg.delete_seq = delete_seq

local updated_json = cjson.encode(msg)

redis.call("ZREM", KEYS[2], raw_entry) -- remove a mensagem antiga do historico
redis.call("ZADD", KEYS[2], msg_id, updated_json) -- adiciona a mensagem atualizada no historico

local event_json = cjson.encode({
    type = "delete",
    seq = delete_seq,
    data = {
        id = msg_id,
        room_id = msg.room_id
    }
})
redis.call("PUBLISH", ARGV[4], event_json) -- publica o evento

return {"DELETED", updated_json}