"""RawEnvelope (efdi.data.v2), the wire message that carries a source's bytes unchanged.

Same fields, numbers and full name as protocols/vendors/random/proto/raw_envelope.proto in the parent EFDI repo, so a message built here
decodes there. It is built from a descriptor in code instead of protoc output, so this repo needs the protobuf runtime and nothing else.

    message RawEnvelope {
      double received_timestamp = 1;  string source = 2;  string protocol = 3;  optional string profile = 4;
      optional string transport = 5;  optional string source_address = 6;  optional uint64 sequence = 7;
      bytes payload = 8;  optional string content_type = 9;
    }
"""
from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

_F = descriptor_pb2.FieldDescriptorProto


def _build():
    pool = descriptor_pool.DescriptorPool()
    proto = descriptor_pb2.FileDescriptorProto(name="efdi_edge_raw_envelope.proto", package="efdi.data.v2", syntax="proto3")
    message = proto.message_type.add(name="RawEnvelope")
    fields = (
        ("received_timestamp", 1, _F.TYPE_DOUBLE, False),
        ("source", 2, _F.TYPE_STRING, False),
        ("protocol", 3, _F.TYPE_STRING, False),
        ("profile", 4, _F.TYPE_STRING, True),
        ("transport", 5, _F.TYPE_STRING, True),
        ("source_address", 6, _F.TYPE_STRING, True),
        ("sequence", 7, _F.TYPE_UINT64, True),
        ("payload", 8, _F.TYPE_BYTES, False),
        ("content_type", 9, _F.TYPE_STRING, True),
    )
    for name, number, kind, optional in fields:
        field = message.field.add(name=name, number=number, type=kind, label=_F.LABEL_OPTIONAL)
        if optional:                       # proto3 "optional" is a synthetic one-field oneof
            field.proto3_optional = True
            field.oneof_index = len(message.oneof_decl)
            message.oneof_decl.add(name="_" + name)
    pool.Add(proto)
    return message_factory.GetMessageClass(pool.FindMessageTypeByName("efdi.data.v2.RawEnvelope"))


RawEnvelope = _build()
FULL_NAME = "efdi.data.v2.RawEnvelope"
