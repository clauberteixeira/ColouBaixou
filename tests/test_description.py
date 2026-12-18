from ytdl.config import Config, load_config, save_config
from ytdl.description import description_text, save_description
from ytdl.formats import parse_info


def _info(**raw):
    return parse_info({"id": "abcdefghijk", "title": "Aula 4", "channel": "Canal", "duration": 3725, **raw})


def test_text_has_header_and_full_description():
    text = description_text(_info(upload_date="20261218", description="Linha 1\nhttps://exemplo.com"))
    assert text.startswith("Título: Aula 4\nCanal: Canal\nPublicado em: 18/12/2026\nDuração: 1:02:05\n"
                           "Link: https://www.youtube.com/watch?v=abcdefghijk\n")
    assert text.endswith("----- Descrição -----\n\nLinha 1\nhttps://exemplo.com\n")


def test_video_without_description_says_so():
    assert "(o vídeo não tem descrição)" in description_text(_info())


def test_txt_goes_next_to_the_file_with_the_same_name(tmp_path):
    media = tmp_path / "Aula 4 (2).mp4"
    path = save_description(media, _info(description="Olá, açúcar"))
    assert path == tmp_path / "Aula 4 (2).txt"
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw  # Bloco de Notas antigo
    assert "Olá, açúcar" in raw.decode("utf-8-sig")


def test_write_failure_does_not_raise(tmp_path):
    assert save_description(tmp_path / "nao-existe" / "x.mp4", _info()) is None


def test_option_is_off_by_default_and_remembered(tmp_path):
    path = tmp_path / "config.json"
    save_config(Config(base_dir=tmp_path), path)
    assert load_config(path).save_description is False
    save_config(Config(base_dir=tmp_path, save_description=True), path)
    assert load_config(path).save_description is True
